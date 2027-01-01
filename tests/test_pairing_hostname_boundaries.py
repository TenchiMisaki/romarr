"""Exercise DNS label boundaries in the native Android pairing parser."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest


def test_android_pairing_hostname_length_boundaries(tmp_path):
    javac = shutil.which("javac")
    java = shutil.which("java")
    if not javac or not java:
        if os.environ.get("ROMARR_REQUIRE_ANDROID_PAIRING_JAVA") == "1":
            pytest.fail("Java is required for pairing hostname checks")
        pytest.skip("Java compiler and runtime are required")

    source = (
        Path(__file__).resolve().parents[1]
        / "desktop/android/app/src/main/java/org/romarr/android/PairingLink.java"
    )
    proof = tmp_path / "PairingHostnameProof.java"
    proof.write_text(
        """package org.romarr.android;
public final class PairingHostnameProof {
 private static String invitation(String hostname) {
  return "romarr://pair?server=https%3A%2F%2F" + hostname;
 }
 private static void reject(String hostname) {
  try {
   PairingLink.origin(invitation(hostname));
  } catch (IllegalArgumentException expected) {
   return;
  }
  throw new AssertionError("Accepted invalid hostname: " + hostname);
 }
 public static void main(String[] args) {
  String label = "a".repeat(63);
  String hostname = label + "." + label + "." + label + "." + "b".repeat(61);
  if (!PairingLink.origin(invitation(hostname)).equals("https://" + hostname)) {
   throw new AssertionError("Lost the longest supported hostname");
  }
  reject(hostname + "b");
  reject(label + "a.example.org");
  reject("romarr.example.org.");
 }
}
""",
        encoding="utf-8",
    )
    # Run the JDK from PATH with fixed arguments and paths from this test.
    subprocess.run(  # noqa: S603
        [javac, "-d", str(tmp_path), str(source), str(proof)], check=True, timeout=60,
    )
    subprocess.run(  # noqa: S603
        [java, "-cp", str(tmp_path), "org.romarr.android.PairingHostnameProof"],
        check=True,
        timeout=10,
    )
