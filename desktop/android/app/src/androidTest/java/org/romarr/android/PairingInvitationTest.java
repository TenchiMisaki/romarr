package org.romarr.android;

import android.app.UiAutomation;
import android.content.Context;
import android.content.SharedPreferences;
import android.view.accessibility.AccessibilityWindowInfo;
import android.widget.EditText;
import androidx.test.core.app.ActivityScenario;
import androidx.test.ext.junit.runners.AndroidJUnit4;
import androidx.test.platform.app.InstrumentationRegistry;
import androidx.test.uiautomator.By;
import androidx.test.uiautomator.BySelector;
import androidx.test.uiautomator.UiDevice;
import androidx.test.uiautomator.UiObject2;
import androidx.test.uiautomator.StaleObjectException;
import androidx.test.uiautomator.Until;
import org.junit.Test;
import org.junit.runner.RunWith;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicBoolean;

import static org.junit.Assert.*;

@RunWith(AndroidJUnit4.class)
public class PairingInvitationTest {
 private static UiObject2 waitFor(UiDevice device, BySelector selector) {
  UiObject2 item=device.wait(Until.findObject(selector),10000);
  assertNotNull("No visible Android control matching "+selector,item);
  return item;
 }

 /** Read the resumed activity identity without retaining a reference across recreation. */
 private static int activityInstanceId(ActivityScenario<MainActivity> scenario) {
  AtomicInteger id=new AtomicInteger();
  scenario.onActivity(activity -> id.set(System.identityHashCode(activity)));
  return id.get();
 }

 /** Attempt the complete opening gesture, returning null if recreation removed the menu or dialog. */
 private static UiObject2 tryOpenPairingInvitation(UiDevice device,Runnable afterMenuTap,Runnable afterOpening) {
  waitFor(device,By.desc("ROMarr menu")).click();
  if (afterMenuTap!=null) afterMenuTap.run();
  UiObject2 item=device.wait(Until.findObject(By.text("Paste pairing invitation…")),10000);
  if (item==null) return null;
  item.click();
  if (afterOpening!=null) afterOpening.run();
  return device.wait(Until.findObject(By.text("Paste pairing invitation")),10000);
 }

 /** Retry once on replacement of the activity, before any pairing data is entered. */
 private static void openPairingInvitation(ActivityScenario<MainActivity> scenario,UiDevice device,
                                          Runnable afterMenuTap,Runnable afterOpening) {
  // A spontaneous recreation can happen before either explicit regression hook.
  // Preserve each hook until it actually runs, without invoking it twice.
  AtomicBoolean menuHookRan=new AtomicBoolean(false);
  AtomicBoolean openingHookRan=new AtomicBoolean(false);
  Runnable menuHook=afterMenuTap==null ? null : () -> {
   if (!menuHookRan.get()) { afterMenuTap.run(); menuHookRan.set(true); }
  };
  Runnable openingHook=afterOpening==null ? null : () -> {
   if (!openingHookRan.get()) { afterOpening.run(); openingHookRan.set(true); }
  };
  int initialActivity=activityInstanceId(scenario);
  UiObject2 dialog;
  try {
   dialog=tryOpenPairingInvitation(device,menuHook,openingHook);
  } catch (StaleObjectException stale) {
   if (activityInstanceId(scenario)==initialActivity) throw stale;
   dialog=null;
  }
  if (dialog==null && activityInstanceId(scenario)!=initialActivity) {
   android.util.Log.i("ROMarrPlugins","Activity recreated while opening pairing; reopening once.");
   int retryActivity=activityInstanceId(scenario);
   boolean menuHookWasPending=afterMenuTap!=null && !menuHookRan.get();
   boolean openingHookWasPending=afterOpening!=null && !openingHookRan.get();
   try {
    dialog=tryOpenPairingInvitation(device,menuHook,openingHook);
   } catch (StaleObjectException stale) {
    if (activityInstanceId(scenario)==retryActivity) throw stale;
    dialog=null;
   }
   // If the pending explicit hook itself recreated the activity, perform the
   // final opening gesture once, without repeating either hook.
   if (dialog==null && activityInstanceId(scenario)!=retryActivity
       && ((menuHookWasPending && menuHookRan.get()) || (openingHookWasPending && openingHookRan.get()))) {
    dialog=tryOpenPairingInvitation(device,null,null);
   }
  }
  assertNotNull("No visible Android pairing invitation dialog",dialog);
  assertTrue("The menu recreation hook must run",afterMenuTap==null || menuHookRan.get());
  assertTrue("The dialog recreation hook must run",afterOpening==null || openingHookRan.get());
 }

 private static void dismissImeIfVisible(UiDevice device) {
  UiAutomation automation=InstrumentationRegistry.getInstrumentation().getUiAutomation();
  for (AccessibilityWindowInfo window : automation.getWindows()) {
   if (window.getType()==AccessibilityWindowInfo.TYPE_INPUT_METHOD) {
    device.pressBack();
    device.waitForIdle();
    return;
   }
  }
 }

 private static void clickPositive(UiDevice device,String expectedLabel) {
  dismissImeIfVisible(device);
  // AlertDialog can expose its themed button text in all caps on a real device.
  UiObject2 positive=waitFor(device,By.res("android","button1"));
  assertTrue("Expected dialog button "+expectedLabel+", got "+positive.getText(),
      expectedLabel.equalsIgnoreCase(positive.getText()));
  positive.click();
 }

 @Test public void discoveryAcceptsOnlyPrivateHttpsOrigins() throws Exception {
  java.net.InetAddress lan=java.net.InetAddress.getByAddress(new byte[]{(byte)192,(byte)168,1,40});
  java.net.InetAddress external=java.net.InetAddress.getByAddress(new byte[]{8,8,8,8});
  java.util.Map<String,byte[]> https=new java.util.HashMap<>();
  https.put("scheme",new byte[]{'h','t','t','p','s'});
  https.put("path",new byte[]{'/'});
  assertEquals("https://192.168.1.40:8443",LanServerDiscovery.address(lan,8443,https));
  assertEquals("https://192.168.1.40",LanServerDiscovery.address(lan,443,https));
  assertEquals("",LanServerDiscovery.address(external,443,https));
  assertEquals("",LanServerDiscovery.address(lan,0,https));
  https.put("path",new byte[]{'/','x'});
  assertEquals("",LanServerDiscovery.address(lan,443,https));
  https.put("path",new byte[]{'/'});
  https.put("scheme",new byte[]{'h','t','t','p'});
  assertEquals("",LanServerDiscovery.address(lan,443,https));
 }

 @Test public void discoversAndReviewsRealLanServer() {
  String expected=InstrumentationRegistry.getArguments().getString("lanAddress");
  org.junit.Assume.assumeNotNull(expected);
  Context ctx=InstrumentationRegistry.getInstrumentation().getTargetContext();
  UiDevice device=UiDevice.getInstance(InstrumentationRegistry.getInstrumentation());
  SharedPreferences saved=ctx.getSharedPreferences("servers",Context.MODE_PRIVATE);
  String name="LAN discovery proof "+System.nanoTime();
  try (ActivityScenario<MainActivity> activity=ActivityScenario.launch(MainActivity.class)) {
   waitFor(device,By.desc("ROMarr menu")).click();
   waitFor(device,By.text("Find LAN servers…")).click();
   waitFor(device,By.text(expected)).click();
   waitFor(device,By.text("Review server address"));
   waitFor(device,By.textContains(expected));
   assertFalse(saved.contains(name));
   waitFor(device,By.clazz(EditText.class.getName())).setText(name);
   clickPositive(device,"Save address");
   waitFor(device,By.textContains("Address saved."));
   assertEquals(expected,saved.getString(name,null));
   assertFalse(device.hasObject(By.textStartsWith("Server ·")));
  } finally {
   saved.edit().remove(name).commit();
  }
 }

 @Test public void reopensPairingInvitationAfterActivityRecreation() {
  UiDevice device=UiDevice.getInstance(InstrumentationRegistry.getInstrumentation());
  try (ActivityScenario<MainActivity> activity=ActivityScenario.launch(MainActivity.class)) {
   // Reproduce recreation after the first dialog is visible, before input.
   int before=activityInstanceId(activity);
   openPairingInvitation(activity,device,null,() -> {
    waitFor(device,By.text("Paste pairing invitation"));
    int hookActivity=activityInstanceId(activity);
    activity.recreate();
    assertNotEquals("Explicit recreation must replace the activity",hookActivity,activityInstanceId(activity));
   });
   waitFor(device,By.clazz(EditText.class.getName()));
   assertNotEquals("Activity really was replaced",before,activityInstanceId(activity));
   assertTrue("Expected Review button", "Review".equalsIgnoreCase(
       waitFor(device,By.res("android","button1")).getText()));
  }
 }

 @Test public void reopensPairingInvitationAfterMenuActivityRecreation() {
  UiDevice device=UiDevice.getInstance(InstrumentationRegistry.getInstrumentation());
  try (ActivityScenario<MainActivity> activity=ActivityScenario.launch(MainActivity.class)) {
   int before=activityInstanceId(activity);
   openPairingInvitation(activity,device,() -> {
    waitFor(device,By.text("Paste pairing invitation…"));
    int hookActivity=activityInstanceId(activity);
    activity.recreate();
    assertNotEquals("Explicit recreation must replace the activity",hookActivity,activityInstanceId(activity));
   },null);
   waitFor(device,By.clazz(EditText.class.getName()));
   assertNotEquals("Activity really was replaced",before,activityInstanceId(activity));
  }
 }

 @Test public void menuReviewsAndSavesAddressWithoutConnecting() {
  Context ctx=InstrumentationRegistry.getInstrumentation().getTargetContext();
  UiDevice device=UiDevice.getInstance(InstrumentationRegistry.getInstrumentation());
  SharedPreferences saved=ctx.getSharedPreferences("servers",Context.MODE_PRIVATE);
  String name="Pairing fixture "+System.nanoTime();
  String origin="https://romarr.example.org:8443";
  try (ActivityScenario<MainActivity> activity=ActivityScenario.launch(MainActivity.class)) {
   assertFalse(saved.contains(name));
   openPairingInvitation(activity,device,null,null);
   waitFor(device,By.clazz(EditText.class.getName()))
       .setText("romarr://pair?server=https%3A%2F%2Fromarr.example.org%3A8443");
   clickPositive(device,"Review");
   waitFor(device,By.text("Review server address"));
   waitFor(device,By.textContains(origin));
   assertFalse(saved.contains(name));
   waitFor(device,By.clazz(EditText.class.getName())).setText(name);
   clickPositive(device,"Save address");
   waitFor(device,By.textContains("Address saved."));
   assertEquals(origin,saved.getString(name,null));
   assertFalse(device.hasObject(By.textStartsWith("Server ·")));
  } finally {
   saved.edit().remove(name).commit();
  }
 }
}
