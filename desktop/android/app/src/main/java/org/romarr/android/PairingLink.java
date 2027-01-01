package org.romarr.android;

import java.net.URI;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.util.Locale;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/** A shareable address hint only; never authenticates a device. */
final class PairingLink {
 private static final String PREFIX = "romarr://pair?server=";
 private static final Pattern ENCODED_TOKEN = Pattern.compile("[A-Za-z0-9._~-]|%[0-9A-Fa-f]{2}");
 private static final Pattern HOST_LABEL = Pattern.compile("[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?");
 private PairingLink() {}

 private static boolean isEncodedServer(String encoded) {
  if (encoded.isEmpty()) {
   return false;
  }
  Matcher token = ENCODED_TOKEN.matcher(encoded);
  int position = 0;
  for (int count = 0; position < encoded.length(); count++) {
   if (count == 768 || !token.region(position, encoded.length()).lookingAt()) {
    return false;
   }
   position = token.end();
  }
  return true;
 }

 private static boolean hasValidHostLabels(String host) {
  if (host.length() > 253) {
   return false;
  }
  String[] labels = host.split("\\.", -1);
  if (labels.length < 2) {
   return false;
  }
  for (String label : labels) {
   if (!HOST_LABEL.matcher(label).matches()) {
    return false;
   }
  }
  return true;
 }

 static String origin(String invitation) {
  if (invitation == null || invitation.length() > 800 || !invitation.startsWith(PREFIX)) {
   throw new IllegalArgumentException("Invalid ROMarr pairing invitation");
  }
  String encoded = invitation.substring(PREFIX.length());
  if (!isEncodedServer(encoded)) {
   throw new IllegalArgumentException("Invalid ROMarr pairing invitation");
  }
  try {
   URI uri = new URI(URLDecoder.decode(encoded, StandardCharsets.UTF_8.name()));
   String path = uri.getRawPath();
   String host = uri.getHost();
   int port = uri.getPort();
   if (!"https".equalsIgnoreCase(uri.getScheme()) || host == null || uri.getRawUserInfo() != null
       || uri.getRawQuery() != null || uri.getRawFragment() != null
       || (path != null && !path.isEmpty() && !path.equals("/"))
       || uri.getRawAuthority().endsWith(":") || port == 0 || port > 65535) throw new IllegalArgumentException();
   host = host.toLowerCase(Locale.ROOT);
   if (!hasValidHostLabels(host) || "localhost".equals(host)
       || host.endsWith(".localhost") || host.startsWith("127.")) throw new IllegalArgumentException();
   return new URI("https", null, host, port == 443 ? -1 : port, null, null, null).toString();
  } catch (Exception invalid) {
   throw new IllegalArgumentException("Invitation must contain only an HTTPS server origin");
  }
 }
}
