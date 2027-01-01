import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import apk_info  # noqa: E402

MANIFEST = """<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android"
    package="com.example.app">
    <application android:name=".App">
        <meta-data android:name="com.google.android.geo.API_KEY"
                   android:value="SECRET-VALUE-MUST-NOT-LEAK" />
        <activity android:name=".MainActivity" android:exported="true">
            <intent-filter>
                <action android:name="android.intent.action.MAIN" />
                <category android:name="android.intent.category.LAUNCHER" />
            </intent-filter>
            <intent-filter android:autoVerify="true">
                <action android:name="android.intent.action.VIEW" />
                <category android:name="android.intent.category.DEFAULT" />
                <category android:name="android.intent.category.BROWSABLE" />
                <data android:scheme="https" android:host="example.com"
                      android:pathPrefix="/item/" />
                <data android:scheme="exampleapp" android:host="open" />
            </intent-filter>
        </activity>
        <activity android:name=".SettingsActivity" android:exported="true" />
        <activity android:name=".InternalActivity" />
        <provider android:name=".DataProvider"
                  android:authorities="com.example.app.data" />
    </application>
</manifest>
"""


class TestApkInfo(unittest.TestCase):
    def test_framework_detection(self):
        flutter = apk_info.detect_framework(
            ["lib/arm64-v8a/libflutter.so", "lib/arm64-v8a/libapp.so",
             "assets/flutter_assets/AssetManifest.json"])
        self.assertEqual(flutter["framework"], "flutter")
        self.assertEqual(flutter["confidence"], "high")
        unity = apk_info.detect_framework(["lib/x86_64/libunity.so",
                                           "lib/x86_64/libil2cpp.so"])
        self.assertEqual(unity["framework"], "unity")
        self.assertFalse(unity["accessibility_tree_expected"])
        native = apk_info.detect_framework(["classes.dex", "resources.arsc"])
        self.assertEqual(native["framework"], "native-or-compose")

    def test_abi_compatibility(self):
        self.assertEqual(apk_info.abi_compatibility([])["status"], "ok")
        self.assertEqual(apk_info.abi_compatibility(["x86_64"])["status"], "ok")
        self.assertEqual(apk_info.abi_compatibility(["arm64-v8a"])["status"],
                         "translated")
        self.assertEqual(apk_info.abi_compatibility(["armeabi-v7a"])["status"],
                         "unsupported")

    def test_badging_parse(self):
        info = apk_info.parse_badging(
            "package: name='com.example.app' versionCode='7' versionName='1.2'\n"
            "sdkVersion:'26'\ntargetSdkVersion:'35'\n"
            "application-label:'Example'\n"
            "launchable-activity: name='com.example.app.MainActivity'\n"
            "uses-permission: name='android.permission.CAMERA'\n"
            "native-code: 'arm64-v8a' 'x86_64'\n")
        self.assertEqual(info["package"], "com.example.app")
        self.assertEqual(info["min_sdk"], 26)
        self.assertEqual(info["permissions"], ["android.permission.CAMERA"])
        self.assertEqual(info["native_code"], ["arm64-v8a", "x86_64"])

    def test_manifest_components_and_deep_links(self):
        info = apk_info.parse_manifest(MANIFEST)
        names = {a["name"]: a["exported"] for a in info["activities"]}
        self.assertEqual(names, {
            "com.example.app.MainActivity": True,
            "com.example.app.SettingsActivity": True,
            "com.example.app.InternalActivity": False,
        })
        urls = [link["url"] for link in info["deep_links"]]
        self.assertIn("https://example.com/item/", urls)
        self.assertIn("exampleapp://open/item/", urls)  # merged <data> semantics
        self.assertEqual(info["application_class"], "com.example.app.App")
        self.assertEqual(info["meta_data_names"],
                         ["com.google.android.geo.API_KEY"])
        self.assertNotIn("SECRET-VALUE-MUST-NOT-LEAK", str(info))


if __name__ == "__main__":
    unittest.main()
