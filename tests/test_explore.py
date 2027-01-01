import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import explore  # noqa: E402

W, H = 1080, 2400


def hierarchy(*nodes: str) -> str:
    return ('<?xml version="1.0" encoding="UTF-8"?>'
            '<hierarchy rotation="0">' + "".join(nodes) + "</hierarchy>")


def node(text="", desc="", rid="", cls="android.widget.Button",
         bounds="[100,100][980,260]", clickable="true", **extra):
    attrs = {
        "text": text, "content-desc": desc, "resource-id": rid, "class": cls,
        "package": "com.example.app", "bounds": bounds, "clickable": clickable,
        "enabled": "true", "checkable": "false", "checked": "false",
        "scrollable": "false", "long-clickable": "false", "password": "false",
        "selected": "false", "focusable": "true", "focused": "false",
    }
    attrs.update(extra)
    rendered = " ".join(f'{k}="{v}"' for k, v in attrs.items())
    return f"<node {rendered} />"


class TestPolicy(unittest.TestCase):
    def test_denylist_en_it(self):
        for label in ["Delete account", "Pay now", "Log out", "Elimina",
                      "Paga", "Esci", "Send message", "Chiama"]:
            self.assertTrue(explore.is_denylisted(label), label)
        for label in ["Get started", "Continue", "Settings", "Profile",
                      "Sender details", "Payment history"]:
            self.assertFalse(explore.is_denylisted(label), label)

    def test_cta_outranks_login_and_destructive_blocked(self):
        xml = hierarchy(
            node(text="Log in", bounds="[100,100][980,260]"),
            node(text="Get started", bounds="[100,300][980,460]"),
            node(text="Delete account", bounds="[100,500][980,660]"),
        )
        actions, blocked = explore.enumerate_actions(
            explore.parse_hierarchy(xml), W, H)
        self.assertEqual(actions[0].label, "Get started")
        self.assertEqual(blocked, ["Delete account"])
        self.assertNotIn("Delete account", [a.label for a in actions])

    def test_clickable_parent_inherits_child_label(self):
        xml = hierarchy(
            '<node text="" content-desc="" resource-id="" '
            'class="android.view.ViewGroup" package="com.example.app" '
            'bounds="[0,2000][360,2400]" clickable="true" enabled="true">'
            + node(text="Profile", cls="android.widget.TextView",
                   bounds="[0,2100][360,2200]", clickable="false")
            + "</node>")
        actions, _ = explore.enumerate_actions(explore.parse_hierarchy(xml), W, H)
        self.assertEqual(actions[0].label, "Profile")
        self.assertGreater(actions[0].score, 80)  # bottom-nav bonus

    def test_form_fill_first_and_classification(self):
        xml = hierarchy(
            node(text="Your name", cls="android.widget.EditText",
                 bounds="[100,100][980,260]", clickable="true"),
            node(text="Email", cls="android.widget.EditText",
                 bounds="[100,300][980,460]", clickable="true"),
            node(text="Continue", bounds="[100,500][980,660]"),
        )
        actions, _ = explore.enumerate_actions(explore.parse_hierarchy(xml), W, H)
        self.assertEqual(actions[0].kind, "fill_form")
        values = [explore.classify_field(f) for f in actions[0].fields]
        self.assertEqual(values, ["Test User", "test@example.com"])

    def test_fingerprint_ignores_dynamic_text(self):
        a = explore.parse_hierarchy(hierarchy(
            node(text="Balance 1,234.56", cls="android.widget.TextView",
                 clickable="false")))
        b = explore.parse_hierarchy(hierarchy(
            node(text="Budget 9,876.54", cls="android.widget.TextView",
                 clickable="false")))
        self.assertEqual(explore.fingerprint(a, "p", "A"),
                         explore.fingerprint(b, "p", "A"))
        self.assertNotEqual(explore.fingerprint(a, "p", "A", exact=True),
                            explore.fingerprint(b, "p", "A", exact=True))

    def test_opaque_screen_fallback(self):
        xml = hierarchy(node(cls="android.view.SurfaceView", clickable="false",
                             bounds="[0,0][1080,2400]"))
        actions, _ = explore.enumerate_actions(explore.parse_hierarchy(xml), W, H)
        self.assertEqual([a.kind for a in actions], ["swipe", "swipe", "tap_xy"])

    def test_fingerprint_ignores_systemui(self):
        base = node(text="Feed", cls="android.widget.TextView", clickable="false")
        a = explore.parse_hierarchy(hierarchy(
            base, node(desc="Wifi signal full.", cls="android.widget.ImageView",
                       clickable="false", package="com.android.systemui")))
        b = explore.parse_hierarchy(hierarchy(
            base, node(desc="Phone three bars.", cls="android.widget.ImageView",
                       clickable="false", package="com.android.systemui")))
        self.assertEqual(explore.fingerprint(a, "p", "A"),
                         explore.fingerprint(b, "p", "A"))

    def test_parse_foreground_fallbacks(self):
        self.assertEqual(
            explore.parse_foreground(
                "topResumedActivity=ActivityRecord{abc u0 "
                "dev.icarus.fixture/.MainActivity t131}"),
            ("dev.icarus.fixture", "dev.icarus.fixture.MainActivity"))
        self.assertEqual(
            explore.parse_foreground(
                "mCurrentFocus=Window{abc u0 com.example.app/com.example.app.Home}"),
            ("com.example.app", "com.example.app.Home"))
        self.assertEqual(explore.parse_foreground("nothing here"), ("", ""))

    def test_scrollable_action(self):
        xml = hierarchy(node(cls="androidx.recyclerview.widget.RecyclerView",
                             clickable="false", scrollable="true",
                             bounds="[0,400][1080,2200]"))
        actions, _ = explore.enumerate_actions(explore.parse_hierarchy(xml), W, H)
        self.assertEqual(actions[0].kind, "scroll")


if __name__ == "__main__":
    unittest.main()
