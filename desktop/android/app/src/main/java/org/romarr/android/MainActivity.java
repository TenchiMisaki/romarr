package org.romarr.android;

import android.app.*;
import android.os.*;
import android.content.*;
import android.net.Uri;
import android.provider.OpenableColumns;
import android.database.Cursor;
import android.webkit.*;
import android.widget.*;
import androidx.core.content.FileProvider;
import com.chaquo.python.Python;
import java.io.*;
import java.net.URI;
import org.json.JSONArray;

/** Native host for the private bundled server and remote HTTPS profiles. */
public final class MainActivity extends androidx.activity.ComponentActivity {
 private WebView web;
 private WebViewClient navigationClient;
 private WebDialogs dialogs;
 private TextView status;
 private LinearLayout toolbar;
 private ImageButton actions;
 private volatile String origin = "";
 private String local = "";
 private volatile boolean destroyed;
 private volatile boolean wantLocal=true;
 private volatile int navigationGeneration;
 private final java.util.Set<String> signInOrigins=java.util.concurrent.ConcurrentHashMap.newKeySet();
 private boolean signingIn;
 private AlertDialog signInPrompt;
 private LanServerDiscovery lanDiscovery;
 static final int SUPPORT_DOCUMENT_REQUEST=13;
 private static final long SUPPORT_MAX_BYTES=64L*1024L*1024L;
 private static final long SUPPORT_MAX_MILLIS=180000L;
 private volatile SupportTransfer activeSupportTransfer;
 // FileChannel implements InterruptibleChannel: closing it from the watchdog
 // releases a worker blocked on a document provider's write pipe.
 static final class SupportTransfer {
  final java.net.HttpURLConnection connection;
  final CancellationSignal openCancellation=new CancellationSignal();
  private java.nio.channels.FileChannel output;
  private boolean cancelled;
  SupportTransfer(java.net.HttpURLConnection connection){this.connection=connection;}
  synchronized void attach(java.nio.channels.FileChannel channel) throws IOException {
   if(cancelled)throw new IOException("Support transfer cancelled");
   output=channel;
  }
  void cancel(){
   java.nio.channels.FileChannel channel;
   synchronized(this){cancelled=true;channel=output;}
   try {if(channel!=null)channel.close();}catch(IOException ignored){}
   try {connection.disconnect();}finally{openCancellation.cancel();}
  }
 }
 private final java.util.concurrent.ExecutorService supportWorker=java.util.concurrent.Executors.newSingleThreadExecutor();
 private final java.util.concurrent.ScheduledExecutorService supportWatchdog=java.util.concurrent.Executors.newSingleThreadScheduledExecutor();
 private volatile String pendingSupportUrl="",pendingSupportOrigin="",pendingSupportUserAgent="";
 private volatile int pendingSupportGeneration;
 // A restored local picker is provisional until the process-owned listener
 // has been authenticated. No saved loopback URL is trusted on its own.
 private boolean restoringLocalSupport;
 private Uri deferredSupportTarget;
 private final java.util.concurrent.ExecutorService worker = java.util.concurrent.Executors.newSingleThreadExecutor();
 @Override public void onCreate(Bundle saved) {
  super.onCreate(saved);
  if(saved!=null) {
   String savedOrigin=saved.getString("romarr.origin","");
   boolean savedLocal=saved.getBoolean("romarr.wantLocal",true);
   String normalized=httpsOrigin(savedOrigin);
   if(!savedLocal && !normalized.isEmpty() && sameOrigin(savedOrigin,normalized)) {
    wantLocal=false;origin=normalized;
   }
   navigationGeneration=saved.getInt("romarr.navigationGeneration",0);
   String savedUrl=saved.getString("romarr.support.url","");
   String savedProfile=saved.getString("romarr.support.origin","");
   int savedGeneration=saved.getInt("romarr.support.generation",navigationGeneration);
   if(savedGeneration==navigationGeneration && sameOrigin(savedProfile,savedOrigin)
       && sameOrigin(savedUrl,savedProfile) && "/api/v1/health/support-bundle".equals(Uri.parse(savedUrl).getPath())
       && (savedLocal || (!wantLocal && sameOrigin(savedProfile,origin)))) {
    pendingSupportUrl=savedUrl;pendingSupportOrigin=savedLocal?savedProfile:origin;
    pendingSupportUserAgent=saved.getString("romarr.support.agent","");
    pendingSupportGeneration=savedGeneration;
    restoringLocalSupport=savedLocal;
    if(savedLocal) {
     String savedTarget=saved.getString("romarr.support.target","");
     Uri target=Uri.parse(savedTarget);
     if("content".equals(target.getScheme()))deferredSupportTarget=target;
    }
   }
  }
  androidx.core.view.WindowCompat.setDecorFitsSystemWindows(getWindow(),false);
  LinearLayout layout = new LinearLayout(this); layout.setOrientation(LinearLayout.VERTICAL);
  layout.setBackgroundColor(android.graphics.Color.rgb(18,20,26));
  androidx.core.view.ViewCompat.setOnApplyWindowInsetsListener(layout,(v,insets) -> {
   androidx.core.graphics.Insets bars=insets.getInsets(androidx.core.view.WindowInsetsCompat.Type.systemBars() | androidx.core.view.WindowInsetsCompat.Type.displayCutout());
   androidx.core.graphics.Insets keyboard=insets.getInsets(androidx.core.view.WindowInsetsCompat.Type.ime());
   v.setPadding(bars.left,bars.top,bars.right,Math.max(bars.bottom,keyboard.bottom));
   return insets;
  });
  toolbar=new LinearLayout(this); toolbar.setGravity(android.view.Gravity.CENTER_VERTICAL);
  toolbar.setPadding(dp(14),dp(6),dp(6),dp(6)); toolbar.setMinimumHeight(dp(60));
  toolbar.setBackgroundColor(android.graphics.Color.rgb(26,29,37));
  ImageView mark=new ImageView(this);mark.setImageResource(R.mipmap.ic_launcher);
  mark.setImportantForAccessibility(android.view.View.IMPORTANT_FOR_ACCESSIBILITY_NO);
  toolbar.addView(mark,new LinearLayout.LayoutParams(dp(32),dp(32)));
  LinearLayout identity=new LinearLayout(this);identity.setOrientation(LinearLayout.VERTICAL);
  identity.setGravity(android.view.Gravity.CENTER_VERTICAL);
  LinearLayout.LayoutParams identitySize=new LinearLayout.LayoutParams(0,-2,1);identitySize.setMargins(dp(10),0,dp(8),0);
  TextView brand=new TextView(this);brand.setText("ROMarr");brand.setTextSize(18);
  brand.setTextColor(android.graphics.Color.rgb(241,245,249));brand.setTypeface(null,android.graphics.Typeface.BOLD);
  brand.setSingleLine(true);identity.addView(brand);
  status=new TextView(this);status.setText("Starting on this device…");status.setTextSize(12);
  status.setTextColor(android.graphics.Color.rgb(169,183,198));status.setSingleLine(true);
  status.setEllipsize(android.text.TextUtils.TruncateAt.END);identity.addView(status);
  if(!wantLocal && !origin.isEmpty()) updateToolbarIdentity(origin);
  toolbar.addView(identity,identitySize);
  actions=new ImageButton(this);actions.setImageResource(R.drawable.ic_more);
  actions.setContentDescription("ROMarr menu");actions.setPadding(dp(12),dp(12),dp(12),dp(12));
  android.util.TypedValue ripple=new android.util.TypedValue();getTheme().resolveAttribute(android.R.attr.selectableItemBackgroundBorderless,ripple,true);
  if(ripple.resourceId!=0) actions.setBackgroundResource(ripple.resourceId);
  actions.setOnClickListener(v -> showActions());toolbar.addView(actions,new LinearLayout.LayoutParams(dp(48),dp(48)));
  layout.addView(toolbar,new LinearLayout.LayoutParams(-1,-2));
  web = new WebView(this);
  web.setFocusable(true); web.setFocusableInTouchMode(true);
  web.setOnTouchListener((view,event) -> {
   if(event.getActionMasked()==android.view.MotionEvent.ACTION_DOWN && !view.hasFocus()) view.requestFocus();
   return false;
  });web.setBackgroundColor(android.graphics.Color.rgb(18,20,26));
  if (BuildConfig.DEBUG) WebView.setWebContentsDebuggingEnabled(true);
  web.getSettings().setJavaScriptEnabled(true); web.getSettings().setDomStorageEnabled(true);
  web.getSettings().setAllowFileAccess(false); web.getSettings().setAllowContentAccess(false);
  web.getSettings().setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
  web.getSettings().setUserAgentString(web.getSettings().getUserAgentString()+" ROMarr-Android");
  web.setDownloadListener((url,userAgent,contentDisposition,mimeType,contentLength) ->
    beginSupportDownload(url,userAgent,contentDisposition,mimeType,contentLength));
  web.setWebViewClient(navigationClient = new WebViewClient() {
   @Override public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
    return navigateRequest(r);
   }
   @Override public void onPageStarted(WebView v,String url,android.graphics.Bitmap icon) {
    String authority=httpsOrigin(url);
    if(!sameOrigin(url,origin) && (wantLocal || authority.isEmpty() || !signInOrigins.contains(authority))) {
     v.stopLoading();
     if(!wantLocal && !authority.isEmpty()) promptSignIn(url,authority,false);
    }
   }
   @Override public WebResourceResponse shouldInterceptRequest(WebView v,WebResourceRequest r) {
    return interceptMainFrame(r);
   }
   @Override public void onReceivedSslError(WebView v, android.webkit.SslErrorHandler h, android.net.http.SslError e) {
    h.cancel(); message("TLS certificate rejected. Use a trusted server certificate.");
   }
  });
  // Without a WebChromeClient the page's confirm()/alert()/prompt() are dropped and
  // file inputs never open: "are you sure?" buttons looked dead in the app.
  web.setWebChromeClient(dialogs = new WebDialogs(this, new WebDialogs.Host() {
   @Override public boolean alive() { return !destroyed && !isFinishing(); }
   @Override public void startFileChooser(Intent intent,int request) { startActivityForResult(intent,request); }
  }));
  layout.addView(web,new LinearLayout.LayoutParams(-1,0,1)); setContentView(layout);
  if(saved!=null) web.restoreState(saved);
  androidx.core.view.WindowInsetsControllerCompat systemBars=new androidx.core.view.WindowInsetsControllerCompat(getWindow(),layout);
  systemBars.setAppearanceLightStatusBars(false);systemBars.setAppearanceLightNavigationBars(false);
  androidx.core.view.ViewCompat.requestApplyInsets(layout);
  getOnBackPressedDispatcher().addCallback(this, new androidx.activity.OnBackPressedCallback(true) {
   @Override public void handleOnBackPressed() { if (web.canGoBack()) web.goBack(); else finish(); }
  });
  worker.execute(() -> {
   try {
    String url=Python.getInstance().getModule("android_backend").callAttr("start",getFilesDir().getAbsolutePath()).toString();
    runOnUiThread(() -> { if (!destroyed) {
     local=url;
     if (wantLocal) local(restoringLocalSupport && sameOrigin(pendingSupportOrigin,local));
    } });
   } catch (Exception e) {
    runOnUiThread(() -> { if (!destroyed && wantLocal) {
     abandonRestoredSupport();
     status.setText("This device unavailable");status.setContentDescription("Local server unavailable. Servers remain available from the ROMarr menu.");
    } });
    android.util.Log.e("ROMarr","Local startup failed",e);
   }
  });
 }
 private int dp(int size) { return Math.round(size*getResources().getDisplayMetrics().density); }
 private void showActions() {
  PopupMenu menu=new PopupMenu(this,actions);
  menu.getMenu().add(0,1,0,"This device").setCheckable(true).setChecked(wantLocal);
  menu.getMenu().add(0,2,1,"Servers…");
  menu.getMenu().add(0,3,2,"Import ROM or DAT…");
  menu.getMenu().add(0,4,3,"Play a local file…");
  menu.getMenu().add(0,5,4,"Connection details");
  menu.getMenu().add(0,6,5,"Privacy policy");
  menu.getMenu().add(0,7,6,"Paste pairing invitation…");
  menu.getMenu().add(0,8,7,"Find LAN servers…");
  menu.setOnMenuItemClickListener(item -> {
   switch(item.getItemId()) {
    case 1: local();break;
    case 2: profiles();break;
    case 3: importFile();break;
    case 4: chooseFile();break;
    case 5: new AlertDialog.Builder(this).setTitle(wantLocal ? "This device" : "Server connection")
     .setMessage(wantLocal ? "Your private local library is available while ROMarr is running. Use Servers for an always-on library." : origin)
     .setPositiveButton("Done",null).show();break;
    case 6: openPrivacyPolicy();break;
    case 7: pastePairingInvitation();break;
    case 8: findLanServers();break;
    default:return false;
   }
   return true;
  });
  menu.show();
 }
 private void findLanServers() {
  AlertDialog progress=new AlertDialog.Builder(this).setTitle("Find LAN servers")
   .setMessage("Looking for HTTPS ROMarr servers on the local network…")
   .setNegativeButton("Cancel",null).create();
  LanServerDiscovery search=new LanServerDiscovery(this,addresses -> {
   if (destroyed || !progress.isShowing()) return;
   progress.dismiss();
   AlertDialog.Builder results=new AlertDialog.Builder(this).setTitle("LAN servers")
    .setNegativeButton("Done",null).setNeutralButton("Enter HTTPS address",(d,w) -> addProfile());
   if (addresses.isEmpty()) {
    results.setMessage("No HTTPS ROMarr servers found. LAN discovery must be enabled on the server.");
   } else {
    results.setItems(addresses.toArray(new String[0]),(d,index) -> reviewPairingInvitation(addresses.get(index)));
   }
   results.show();
  });
  lanDiscovery=search;
  progress.setOnDismissListener(dialog -> {
   search.close();
   if (lanDiscovery==search) lanDiscovery=null;
  });
  progress.show();
  search.start();
 }
 private void pastePairingInvitation() {
  EditText text=new EditText(this);
  text.setHint("romarr://pair?server=…");text.setSingleLine(true);
  text.setInputType(android.text.InputType.TYPE_CLASS_TEXT | android.text.InputType.TYPE_TEXT_VARIATION_URI);
  new AlertDialog.Builder(this).setTitle("Paste pairing invitation").setView(text)
   .setNegativeButton("Cancel",null).setPositiveButton("Review",(dialog,button) -> {
    try { reviewPairingInvitation(profileOrigin(PairingLink.origin(text.getText().toString().trim()))); }
    catch (Exception invalid) { message("Paste a valid ROMarr HTTPS pairing invitation. Nothing was saved."); }
   }).show();
 }
 private void reviewPairingInvitation(String address) {
  EditText name=new EditText(this);name.setSingleLine(true);name.setHint("Profile name");
  new AlertDialog.Builder(this).setTitle("Review server address")
   .setMessage(address+"\n\nSave this address only. ROMarr will not connect or sign in.")
   .setView(name).setNegativeButton("Cancel",null)
   .setPositiveButton("Save address",(dialog,button) -> {
    String label=name.getText().toString().trim();
    SharedPreferences prefs=getSharedPreferences("servers",MODE_PRIVATE);
    if (label.isEmpty() || label.length()>80 || prefs.contains(label)) {
     message("Choose a new profile name. No saved address was replaced.");return;
    }
    prefs.edit().putString(label,address).apply();
    message("Address saved. Choose it in Servers when you’re ready to connect.");
   }).show();
 }
 private void openPrivacyPolicy() {
  try { startActivity(new Intent(Intent.ACTION_VIEW,Uri.parse("https://romarr.app/privacy"))); }
  catch(ActivityNotFoundException e) { message("No browser installed. Privacy policy: https://romarr.app/privacy"); }
 }
 private static boolean sameOrigin(String a,String b) {
  try { URI x=new URI(a),y=new URI(b); return x.getScheme().equalsIgnoreCase(y.getScheme()) && x.getHost().equalsIgnoreCase(y.getHost()) && effectivePort(x)==effectivePort(y); }
  catch (Exception e) { return false; }
 }
 private static int effectivePort(URI uri) { return uri.getPort()>=0 ? uri.getPort() : ("https".equalsIgnoreCase(uri.getScheme()) ? 443 : 80); }
 private static String httpsOrigin(String url) {
  try {
   URI uri=new URI(url);
   if (!"https".equalsIgnoreCase(uri.getScheme()) || uri.getHost()==null || uri.getRawUserInfo()!=null) return "";
   return new URI("https",null,uri.getHost().toLowerCase(java.util.Locale.ROOT),effectivePort(uri)==443 ? -1 : uri.getPort(),null,null,null).toString();
  } catch(Exception e) { return ""; }
 }
 private static String profileOrigin(String url) throws java.net.URISyntaxException {
  URI uri=new URI(url.trim());
  String result=httpsOrigin(url.trim());
  if (result.isEmpty() || uri.getRawQuery()!=null || uri.getRawFragment()!=null
      || !(uri.getRawPath()==null || uri.getRawPath().isEmpty() || uri.getRawPath().equals("/"))
      || uri.getPort()==0 || uri.getPort()>65535) throw new IllegalArgumentException("Invalid HTTPS origin");
  return result;
 }
 private void clearSignIn() {
  if (signInPrompt!=null) {signInPrompt.dismiss();signInPrompt=null;}
  signInOrigins.clear(); signingIn=false;
 }
 private boolean navigateRequest(WebResourceRequest request) {
  String target=request.getUrl().toString();
  if (sameOrigin(target,origin)) {if(request.isForMainFrame()) signingIn=false;return false;}
  if (!request.isForMainFrame()) return true;
  String authority=httpsOrigin(target);
  if (!wantLocal && !authority.isEmpty()) {
   if (signInOrigins.contains(authority) && (request.isRedirect() || (signingIn && sameOrigin(target,web.getUrl())))) {signingIn=true;return false;}
   if (request.isRedirect()) {promptSignIn(target,authority);return true;}
  }
  if (request.isRedirect() && !wantLocal) {message("Sign-in redirects require HTTPS and a valid authority.");return true;}
  Uri uri=request.getUrl();
  if ("https".equals(uri.getScheme()) || "http".equals(uri.getScheme())) {
   try {startActivity(new Intent(Intent.ACTION_VIEW,uri));}
   catch(ActivityNotFoundException e) {message("No browser installed.");}
  }
  return true;
 }
 private WebResourceResponse interceptMainFrame(WebResourceRequest request) {
  if(!request.isForMainFrame()) return null;
  String target=request.getUrl().toString(),profile=origin;
  int generation=navigationGeneration;
  String authority=httpsOrigin(target);
  if(sameOrigin(target,profile) || (!wantLocal && !authority.isEmpty() && signInOrigins.contains(authority))) return null;
  // WebView does not invoke shouldOverrideUrlLoading for form POSTs.
  // Interception rejects their bytes before networking, on every HTTP verb.
  if(!destroyed && !wantLocal && !authority.isEmpty()) runOnUiThread(() -> {
   if(!destroyed && !wantLocal && generation==navigationGeneration && profile.equals(origin))
    promptSignIn(target,authority,"GET".equalsIgnoreCase(request.getMethod()));
  });
  byte[] body="<!doctype html><title>Sign-in approval required</title><p>This request was blocked. Approve the sign-in authority, then retry sign-in from your server.</p>".getBytes(java.nio.charset.StandardCharsets.UTF_8);
  return new WebResourceResponse("text/html","UTF-8",403,"Sign-in approval required",java.util.Collections.singletonMap("Cache-Control","no-store"),new ByteArrayInputStream(body));
 }
 private void promptSignIn(String target,String authority) { promptSignIn(target,authority,true); }
 private void promptSignIn(String target,String authority,boolean replayGet) {
  if (destroyed || wantLocal) return;
  if(signInPrompt!=null) signInPrompt.dismiss();
  final int generation=navigationGeneration;
  final String profile=origin;
  String host=Uri.parse(authority).getAuthority();
  signInPrompt=new AlertDialog.Builder(this).setTitle("Allow sign-in redirect?")
   .setMessage("Server " + Uri.parse(profile).getAuthority() + " requests HTTPS sign-in at " + host + ". Allow this authority inside ROMarr for the current server selection?" + (replayGet ? "" : " This form submission was blocked. Approval returns to your server; retry sign-in there. Form data is not replayed."))
   .setNegativeButton("Cancel",null).setPositiveButton("Allow sign-in",(d,w) -> {
    if (!destroyed && !wantLocal && generation==navigationGeneration && profile.equals(origin)) {
     signInOrigins.add(authority);signingIn=true;web.loadUrl(replayGet ? target : profile);
    }
   }).create();
  signInPrompt.show();
 }
 private void open(String url) {
  origin=url;web.loadUrl(url);
  updateToolbarIdentity(url);
 }
 private void updateToolbarIdentity(String url) {
  status.setText(url.equals(local) ? "This device" : "Server · " + Uri.parse(url).getAuthority());
  status.setContentDescription(url.equals(local) ? "This device. Private local library." : "Connected server " + url + ". Full address in Connection details.");
 }
 private void local() { local(false); }
 private void local(boolean resumeSupport) {
  clearSignIn();
  wantLocal=true;
  if(!resumeSupport)abandonRestoredSupport();
  final int generation=resumeSupport?navigationGeneration:++navigationGeneration;
  cancelSupportTransfer();
  if (local.isEmpty()) return;
  worker.execute(() -> {
   try {
    String cookie=Python.getInstance().getModule("android_backend").callAttr("session_cookie").toString();
    runOnUiThread(() -> {
     if (!destroyed && wantLocal && generation==navigationGeneration) CookieManager.getInstance().setCookie(local,cookie,accepted -> {
      if (!destroyed && wantLocal && generation==navigationGeneration) {
       if(accepted) {
        open(local);
        if(restoringLocalSupport) {
         restoringLocalSupport=false;
         Uri target=deferredSupportTarget;deferredSupportTarget=null;
         if(target!=null) completeSupportSelection(target);
        }
       } else abandonRestoredSupport();
      }
     });
    });
   } catch (Exception e) { runOnUiThread(() -> {
    if(!destroyed && wantLocal && generation==navigationGeneration) {
     abandonRestoredSupport();message("Could not authenticate the local session.");
    }
   }); }
  });
 }
 private void remote(String url) {
  try { String canonical=profileOrigin(url); clearSignIn(); abandonRestoredSupport(); wantLocal=false; navigationGeneration++; cancelSupportTransfer(); open(canonical); }
  catch(Exception e) { message("Enter a valid HTTPS server origin."); }
 }
 private void profiles() {
  android.content.SharedPreferences prefs=getSharedPreferences("servers",MODE_PRIVATE);
  java.util.ArrayList<String> names=new java.util.ArrayList<>(prefs.getAll().keySet());
  java.util.Collections.sort(names); names.add("Add HTTPS server");
  new AlertDialog.Builder(this).setTitle("Server profiles").setItems(names.toArray(new String[0]),(d,n) -> {
   if (n==names.size()-1) { addProfile(); return; }
   String name=names.get(n);
   new AlertDialog.Builder(this).setTitle(name).setItems(new String[]{"Connect","Delete"},(x,a) -> {
    if (a==0) {
     try {String canonical=profileOrigin(prefs.getString(name,"")); prefs.edit().putString(name,canonical).apply(); remote(canonical);}
     catch(Exception e) {message("Saved server must be a valid HTTPS origin.");}
    } else prefs.edit().remove(name).apply();
   }).show();
  }).show();
 }
 private void addProfile() {
  LinearLayout form=new LinearLayout(this); form.setOrientation(LinearLayout.VERTICAL);
  EditText name=new EditText(this), address=new EditText(this);
  name.setHint("Profile name"); address.setHint("https://romarr.example.com");
  address.setInputType(17); form.addView(name); form.addView(address);
  new AlertDialog.Builder(this).setTitle("Add server").setView(form).setNegativeButton("Cancel",null)
   .setPositiveButton("Save",(d,w) -> {
    try {
     String url=profileOrigin(address.getText().toString());
     if (name.getText().toString().trim().isEmpty()) throw new IllegalArgumentException();
     getSharedPreferences("servers",MODE_PRIVATE).edit().putString(name.getText().toString().trim(),url).apply(); remote(url);
    } catch (Exception e) { message("Enter a named HTTPS origin without credentials, path, query or fragment."); }
   }).show();
 }
 private static String utf8Prefix(String value,int limit) {
  StringBuilder result=new StringBuilder(); int bytes=0;
  for(int offset=0;offset<value.length();) {
   int point=value.codePointAt(offset); String part=new String(Character.toChars(point));
   int count=part.getBytes(java.nio.charset.StandardCharsets.UTF_8).length;
   if(bytes+count>limit) break;
   result.append(part); bytes+=count; offset+=Character.charCount(point);
  }
  return result.toString();
 }
 private static String importName(String display) {
  if(display==null) return "import.rom";
  StringBuilder cleaned=new StringBuilder();
  display.codePoints().forEach(point -> cleaned.appendCodePoint(point=='/' || point=='\\' || Character.isISOControl(point) ? '_' : point));
  String name=cleaned.toString();
  if(name.isEmpty() || name.equals(".") || name.equals("..")) return "import.rom";
  // Leave 13 bytes for the backend's collision prefix on 255-byte filesystems.
  if(name.getBytes(java.nio.charset.StandardCharsets.UTF_8).length>240) {
   int dot=name.lastIndexOf('.');
   String suffix=dot>0 ? name.substring(dot) : "";
   if(suffix.getBytes(java.nio.charset.StandardCharsets.UTF_8).length>32) suffix="";
   name=utf8Prefix(name,240-suffix.getBytes(java.nio.charset.StandardCharsets.UTF_8).length)+suffix;
  }
  return name;
 }
 private void importFile() {
  new AlertDialog.Builder(this).setTitle("Import to this device").setItems(new String[]{"ROM file", "DAT checksums (.dat, .xml or .zip)"}, (d,n) -> pickImport(n == 0 ? 10 : 11)).show();
 }
 private void pickImport(int code) {
  Intent i=new Intent(Intent.ACTION_OPEN_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE).setType("*/*");
  startActivityForResult(i,code);
 }
 @Override protected void onActivityResult(int request,int result,Intent data) {
  super.onActivityResult(request,result,data);
  if(request==SUPPORT_DOCUMENT_REQUEST) {
   if(result!=RESULT_OK || data==null || data.getData()==null) {
    restoringLocalSupport=false;deferredSupportTarget=null;
    pendingSupportUrl=pendingSupportOrigin=pendingSupportUserAgent="";
    supportDownloadResult("cancelled","Download cancelled.");return;
   }
   Uri target=data.getData();
   if(restoringLocalSupport)deferredSupportTarget=target;
   else completeSupportSelection(target);
   return;
  }
  if (dialogs!=null && dialogs.onActivityResult(request,result,data)) return;
  if ((request!=10 && request!=11) || result!=RESULT_OK || data==null || data.getData()==null) return;
  Uri uri=data.getData();
  worker.execute(() -> {
   File partial=null;
   try {
    String name="import.rom";
    try (Cursor c=getContentResolver().query(uri,new String[]{OpenableColumns.DISPLAY_NAME},null,null,null)) {
     if (c!=null && c.moveToFirst()) name=c.getString(0);
    }
    name=importName(name);
    File folder=new File(getFilesDir(),request==11 ? "dats" : "library/Imported"); folder.mkdirs();
    File staging=new File(getFilesDir(),"staging"); staging.mkdirs();
    partial=File.createTempFile("import-",".partial",staging);
    try (InputStream in=getContentResolver().openInputStream(uri); OutputStream out=new FileOutputStream(partial)) {
     if (in==null) throw new IOException();
     byte[] buf=new byte[65536]; int n; while ((n=in.read(buf))!=-1) out.write(buf,0,n);
    }
    Python.getInstance().getModule("android_backend").callAttr("publish_import",getFilesDir().getAbsolutePath(),partial.getAbsolutePath(),name,request==11);
    if (request==11) Python.getInstance().getModule("android_backend").callAttr("refresh_dats",getFilesDir().getAbsolutePath());
    runOnUiThread(() -> message(request==11 ? "DAT copied and checksum catalogue reloaded. Check DAT status in ROMarr." : "Copied to private library/Imported. Scan this folder in ROMarr. Imports remain unverified until checked against a DAT."));
   } catch (Exception e) { runOnUiThread(() -> message("Import failed. Check storage and file access.")); }
   finally { if (partial!=null) partial.delete(); }
  });
 }
 private void chooseFile() {
  worker.execute(() -> {
   try {
    JSONArray rows=new JSONArray(Python.getInstance().getModule("android_backend").callAttr("library_files",getFilesDir().getAbsolutePath()).toString());
    String[] paths=new String[rows.length()]; for(int i=0;i<paths.length;i++) paths[i]=rows.getString(i);
    runOnUiThread(() -> { if (!destroyed) new AlertDialog.Builder(this).setTitle("Open in compatible emulator")
      .setItems(paths,(d,n) -> launch(paths[n])).setNegativeButton("Cancel",null).show(); });
   } catch (Exception e) { runOnUiThread(() -> message("Could not list local library.")); }
  });
 }
 private void discardSupportSelection(Uri target) {
  if(target!=null) supportWorker.execute(() -> {
   try {getContentResolver().delete(target,null,null);}catch(Exception ignored){}
  });
 }
 private void abandonRestoredSupport() {
  if(!restoringLocalSupport)return;
  restoringLocalSupport=false;
  discardSupportSelection(deferredSupportTarget);deferredSupportTarget=null;
  pendingSupportUrl=pendingSupportOrigin=pendingSupportUserAgent="";
  message("The local session changed. Try downloading the support bundle again.");
 }
 private void completeSupportSelection(Uri target) {
  String url=pendingSupportUrl,profile=pendingSupportOrigin,agent=pendingSupportUserAgent;
  int generation=pendingSupportGeneration;
  pendingSupportUrl=pendingSupportOrigin=pendingSupportUserAgent="";
  // Check the current, authenticated origin before accessing its cookies.
  if(profile.isEmpty() || !supportContextCurrent(profile,generation) || !sameOrigin(url,profile)) {
   discardSupportSelection(target);
   supportDownloadResult("failed","The connection changed. Try downloading the support bundle again.");
   return;
  }
  String cookie=CookieManager.getInstance().getCookie(profile);
  supportWorker.execute(() -> saveSupportBundle(url,profile,agent,cookie,generation,target));
 }
 private void beginSupportDownload(String url,String userAgent,String contentDisposition,String mimeType,long contentLength) {
  if(destroyed || !sameOrigin(url,origin) || !"/api/v1/health/support-bundle".equals(Uri.parse(url).getPath())
      || (mimeType!=null && !mimeType.toLowerCase(java.util.Locale.ROOT).startsWith("application/zip"))
      || contentLength>SUPPORT_MAX_BYTES) {
   supportDownloadResult("failed","The support bundle download was refused.");return;
  }
  java.util.regex.Matcher match=java.util.regex.Pattern.compile("romarr-support-\\d{8}-\\d{6}\\.zip",java.util.regex.Pattern.CASE_INSENSITIVE)
    .matcher(contentDisposition==null?"":contentDisposition);
  String name=match.find()?match.group():"romarr-support.zip";
  pendingSupportUrl=url;pendingSupportOrigin=origin;pendingSupportUserAgent=userAgent==null?"":userAgent;
  pendingSupportGeneration=navigationGeneration;
  Intent save=new Intent(Intent.ACTION_CREATE_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE)
    .setType("application/zip").putExtra(Intent.EXTRA_TITLE,name);
  try {startActivityForResult(save,SUPPORT_DOCUMENT_REQUEST);}
  catch(ActivityNotFoundException e) {
   pendingSupportUrl=pendingSupportOrigin=pendingSupportUserAgent="";
   supportDownloadResult("failed","No document provider is available to save the ZIP.");
  }
 }
 private boolean supportContextCurrent(String profile,int generation) {
  return !destroyed && generation==navigationGeneration && profile.equals(origin);
 }
 private void cancelSupportTransfer() {
  SupportTransfer transfer=activeSupportTransfer;
  if(transfer!=null) supportWatchdog.execute(transfer::cancel);
 }
 private void checkSupportTransfer(String profile,int generation,long deadline) throws IOException {
  if(!supportContextCurrent(profile,generation) || android.os.SystemClock.elapsedRealtime()>=deadline) throw new IOException();
 }
 private void saveSupportBundle(String url,String profile,String userAgent,String cookie,int generation,Uri target) {
  long deadline=android.os.SystemClock.elapsedRealtime()+SUPPORT_MAX_MILLIS;
  try {
   if(url.isEmpty() || profile.isEmpty() || !sameOrigin(url,profile)
       || !"/api/v1/health/support-bundle".equals(Uri.parse(url).getPath())) throw new IOException();
   checkSupportTransfer(profile,generation,deadline);
   java.net.HttpURLConnection connection=(java.net.HttpURLConnection)new java.net.URL(url).openConnection();
   SupportTransfer transfer=new SupportTransfer(connection);
   activeSupportTransfer=transfer;
   java.util.concurrent.ScheduledFuture<?> expiry=null;
   try {
    checkSupportTransfer(profile,generation,deadline);
    expiry=supportWatchdog.schedule(transfer::cancel,
      Math.max(0L,deadline-android.os.SystemClock.elapsedRealtime()),java.util.concurrent.TimeUnit.MILLISECONDS);
    connection.setInstanceFollowRedirects(false);connection.setConnectTimeout(15000);connection.setReadTimeout(120000);
    if(cookie!=null&&!cookie.isEmpty())connection.setRequestProperty("Cookie",cookie);
    if(userAgent!=null&&!userAgent.isEmpty())connection.setRequestProperty("User-Agent",userAgent);
    if(connection.getResponseCode()!=200)throw new IOException();
    String type=connection.getContentType();
    long declared=connection.getContentLengthLong();
    if(type==null || !type.toLowerCase(java.util.Locale.ROOT).startsWith("application/zip")
        || declared==0 || declared>SUPPORT_MAX_BYTES)throw new IOException();
    try(InputStream raw=connection.getInputStream();BufferedInputStream in=new BufferedInputStream(raw)) {
     ParcelFileDescriptor descriptor=getContentResolver().openFileDescriptor(target,"w",transfer.openCancellation);
     if(descriptor==null)throw new IOException();
     try(FileOutputStream out=new ParcelFileDescriptor.AutoCloseOutputStream(descriptor)) {
      java.nio.channels.FileChannel channel=out.getChannel();
      transfer.attach(channel);
      byte[] signature=new byte[4];int read=0;
      while(read<signature.length) {
       checkSupportTransfer(profile,generation,deadline);
       int count=in.read(signature,read,signature.length-read);if(count<0)break;read+=count;
      }
      checkSupportTransfer(profile,generation,deadline);
      boolean zip=read==4&&signature[0]=='P'&&signature[1]=='K'&&
        ((signature[2]==3&&signature[3]==4)||(signature[2]==5&&signature[3]==6)||(signature[2]==7&&signature[3]==8));
      if(!zip)throw new IOException();
      writeSupportBytes(channel,signature,signature.length,profile,generation,deadline);
      long total=4;byte[] buffer=new byte[65536];int count;
      while((count=in.read(buffer))!=-1) {
       checkSupportTransfer(profile,generation,deadline);
       total+=count;if(total>SUPPORT_MAX_BYTES)throw new IOException();
       writeSupportBytes(channel,buffer,count,profile,generation,deadline);
      }
      checkSupportTransfer(profile,generation,deadline);
      if(total<4 || (declared>=0 && total!=declared))throw new IOException();
     }
    }
    checkSupportTransfer(profile,generation,deadline);
   } finally {
    activeSupportTransfer=null;
    if(expiry!=null)expiry.cancel(false);
    connection.disconnect();
   }
   runOnUiThread(() -> {
    if(supportContextCurrent(profile,generation))supportDownloadResult("saved","Support bundle saved.");
   });
  } catch(Exception error) {
   try {getContentResolver().delete(target,null,null);}catch(Exception ignored){}
   runOnUiThread(() -> {
    if(supportContextCurrent(profile,generation))supportDownloadResult("failed","The ZIP could not be saved. Try again.");
   });
  }
 }
 private void writeSupportBytes(java.nio.channels.FileChannel channel,byte[] bytes,int count,
     String profile,int generation,long deadline) throws IOException {
  java.nio.ByteBuffer buffer=java.nio.ByteBuffer.wrap(bytes,0,count);
  while(buffer.hasRemaining()) {
   checkSupportTransfer(profile,generation,deadline);
   channel.write(buffer);
  }
 }
 private void supportDownloadResult(String state,String detail) {
  runOnUiThread(() -> {
   if(destroyed)return;
   String script="window.romarrNativeSupportDownloadComplete&&window.romarrNativeSupportDownloadComplete("+
     org.json.JSONObject.quote(state)+","+org.json.JSONObject.quote(detail)+");";
   web.evaluateJavascript(script,null);
  });
 }
 private void launch(String path) {
  try {
   for (String part:path.split("/")) if (part.toLowerCase(java.util.Locale.ROOT).startsWith(".romarr")) throw new IOException();
   File root=new File(getFilesDir(),"library").getCanonicalFile(), f=new File(root,path).getCanonicalFile();
   if (!f.getPath().startsWith(root.getPath()+File.separator) || !f.isFile()) throw new IOException();
   for (String part:f.getPath().substring(root.getPath().length()+1).split(java.util.regex.Pattern.quote(File.separator))) {
    if (part.toLowerCase(java.util.Locale.ROOT).startsWith(".romarr")) throw new IOException();
   }
   Uri uri=FileProvider.getUriForFile(this,getPackageName()+".files",f);
   Intent i=new Intent(Intent.ACTION_VIEW).setDataAndType(uri,"application/octet-stream");
   i.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION); i.setClipData(ClipData.newRawUri("ROMarr file",uri));
   startActivity(Intent.createChooser(i,"Open with compatible emulator"));
  } catch (ActivityNotFoundException e) { message("Install an emulator supporting ACTION_VIEW content URIs. Some require their own file picker."); }
  catch (Exception e) { message("Could not share this local file."); }
 }
 private void message(String text) { if (!destroyed) new AlertDialog.Builder(this).setMessage(text).setPositiveButton("OK",null).show(); }
 @Override protected void onSaveInstanceState(Bundle out) {
  out.putString("romarr.origin",restoringLocalSupport?pendingSupportOrigin:origin);out.putBoolean("romarr.wantLocal",wantLocal);
  out.putInt("romarr.navigationGeneration",navigationGeneration);
  out.putString("romarr.support.url",pendingSupportUrl);
  out.putString("romarr.support.origin",pendingSupportOrigin);
  out.putString("romarr.support.agent",pendingSupportUserAgent);
  out.putInt("romarr.support.generation",pendingSupportGeneration);
  if(restoringLocalSupport && deferredSupportTarget!=null)
   out.putString("romarr.support.target",deferredSupportTarget.toString());
  web.saveState(out);super.onSaveInstanceState(out);
 }
 @Override protected void onDestroy() { destroyed=true; cancelSupportTransfer(); supportWorker.shutdown(); supportWatchdog.shutdown(); if (lanDiscovery!=null) lanDiscovery.close(); if (dialogs!=null) dialogs.cancelPending(); clearSignIn(); web.stopLoading(); web.destroy(); worker.shutdown(); super.onDestroy(); }
}
