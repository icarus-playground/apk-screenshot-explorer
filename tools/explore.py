#!/usr/bin/env python3
"""Runtime explorer: gather screenshots from an unknown Android app.

Policy (the part no off-the-shelf tool exposes):

* State = foreground package/activity + accessibility hierarchy.
  Two fingerprints, DroidBot-style: a structural hash (ids, descriptions,
  classes, clickability, quantized bounds; text stripped) for dedup, and an
  exact hash (structural + normalized text) to catch tab-content swaps.
  Screenshot on novel structural state; cap exact-only novelties per state.
* Traversal = greedy DFS over a UI Transition Graph. Actions are scored:
  form-fill > primary CTA / skip / allow > bottom-nav tabs > labelled
  controls > list items > scroll > icon-only. Backtrack with Back, verify
  against the graph, replay a recorded path when Back does not land where
  expected, relaunch as a last resort. Never `pm clear` mid-exploration:
  it would destroy the onboarding progress just achieved.
* Safety = a multilingual denylist (delete/pay/logout/call/send/...) whose
  elements are recorded as seen-not-tapped, confirmation dialogs defaulting
  to Cancel, no long-press, no swipe-to-dismiss.
* Forms are filled from field semantics (hint/label/id/input type) with
  dummy data before the CTA is tapped.
* Permission dialogs are pre-empted by granting manifest permissions at
  install; a watcher still handles any system dialog that appears.
* Opaque screens (Unity/WebView/canvas, empty accessibility tree) fall back
  to a small set of coordinate gestures, once each, and are flagged.

Device layer is uiautomator2 (warm on-device server; ~200 ms hierarchy
dumps vs ~2 s cold `adb shell uiautomator dump`). Raw adb is used for
install/grant/launch/logcat.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree

# ------------------------------------------------------------------- policy

DENYLIST = re.compile(
    r"\b(delete|remove|erase|destroy|pay|buy|purchase|checkout|order now|"
    r"logout|log out|sign out|call|send|transfer|withdraw|uninstall|"
    r"reset|clear data|deactivate|close account|unsubscribe|"
    r"elimina|rimuovi|cancella|paga|acquista|ordina|esci|chiama|invia|"
    r"trasferisci|preleva|disinstalla|azzera|disattiva|chiudi account)\b",
    re.IGNORECASE,
)

CTA_STRONG = [
    "get started", "continue", "next", "skip", "allow", "while using the app",
    "only this time", "done", "finish", "start", "agree", "accept", "ok",
    "got it", "enable", "turn on", "yes, continue", "proceed", "confirm",
    "inizia", "continua", "avanti", "salta", "consenti", "fatto", "accetta",
    "attiva", "procedi", "conferma",
]
CTA_WEAK = [
    "home", "explore", "search", "profile", "settings", "account", "menu",
    "more", "details", "view", "open", "add", "create", "new", "edit",
    "save", "apply", "try", "sample", "guest", "demo",
    "cerca", "profilo", "impostazioni", "dettagli", "aggiungi", "salva",
]
LOGIN_PENALTY = ["log in", "login", "sign in", "sign up", "create account",
                 "accedi", "registrati", "restore", "import", "ripristina"]
CANCEL_WORDS = ["cancel", "keep", "no", "not now", "later", "annulla",
                "mantieni", "non ora", "più tardi"]
SYSTEM_PACKAGES = {
    "com.google.android.permissioncontroller",
    "com.android.permissioncontroller",
    "com.android.packageinstaller",
    "com.google.android.packageinstaller",
    "android",
}
CRASH_TEXT = re.compile(r"keeps stopping|isn't responding|is not responding|"
                        r"has stopped|continua a interrompersi|non risponde",
                        re.IGNORECASE)


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").strip().lower()
    text = re.sub(r"\d+", "#", text)
    return re.sub(r"\s+", " ", text)


def is_denylisted(label: str) -> bool:
    return bool(DENYLIST.search(label or ""))


# ---------------------------------------------------------------- hierarchy

BOUNDS_RE = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")


@dataclass
class Node:
    text: str = ""
    desc: str = ""
    resource_id: str = ""
    class_name: str = ""
    package: str = ""
    bounds: tuple[int, int, int, int] = (0, 0, 0, 0)
    clickable: bool = False
    long_clickable: bool = False
    scrollable: bool = False
    checkable: bool = False
    checked: bool = False
    enabled: bool = True
    selected: bool = False
    password: bool = False
    children: list["Node"] = field(default_factory=list)

    @property
    def center(self) -> tuple[int, int]:
        x1, y1, x2, y2 = self.bounds
        return (x1 + x2) // 2, (y1 + y2) // 2

    @property
    def width(self) -> int:
        return self.bounds[2] - self.bounds[0]

    @property
    def height(self) -> int:
        return self.bounds[3] - self.bounds[1]

    @property
    def visible(self) -> bool:
        return self.width > 0 and self.height > 0

    @property
    def editable(self) -> bool:
        return "EditText" in self.class_name or self.password

    def own_label(self) -> str:
        return (self.text or self.desc or "").strip()

    def label(self) -> str:
        """Own text/desc, else the joined labels of descendants (clickable
        containers often carry no text themselves)."""
        own = self.own_label()
        if own:
            return own
        parts: list[str] = []
        stack = list(self.children)
        while stack and len(parts) < 4:
            node = stack.pop(0)
            if node.own_label():
                parts.append(node.own_label())
            stack.extend(node.children)
        return " · ".join(parts)

    def identity(self) -> str:
        if self.resource_id:
            return f"id:{self.resource_id}"
        label = normalize(self.label())
        if label:
            return f"label:{label}"
        cx, cy = self.center
        return f"class:{self.class_name}@{cx // 80},{cy // 80}"


def _node_from(elem) -> Node:
    m = BOUNDS_RE.search(elem.get("bounds", ""))
    bounds = tuple(int(g) for g in m.groups()) if m else (0, 0, 0, 0)
    node = Node(
        text=elem.get("text", ""), desc=elem.get("content-desc", ""),
        resource_id=elem.get("resource-id", ""), class_name=elem.get("class", ""),
        package=elem.get("package", ""), bounds=bounds,  # type: ignore[arg-type]
        clickable=elem.get("clickable") == "true",
        long_clickable=elem.get("long-clickable") == "true",
        scrollable=elem.get("scrollable") == "true",
        checkable=elem.get("checkable") == "true",
        checked=elem.get("checked") == "true",
        enabled=elem.get("enabled", "true") == "true",
        selected=elem.get("selected") == "true",
        password=elem.get("password") == "true",
    )
    node.children = [_node_from(child) for child in elem]
    return node


def parse_hierarchy(xml_text: str) -> list[Node]:
    """Flatten the hierarchy; parents keep their children for label lookup."""
    if not xml_text or "<hierarchy" not in xml_text:
        return []
    try:
        root = ElementTree.fromstring(xml_text)
    except ElementTree.ParseError:
        return []
    flat: list[Node] = []

    def walk(node: Node) -> None:
        flat.append(node)
        for child in node.children:
            walk(child)

    for child in root:
        walk(_node_from(child))
    return flat


def fingerprint(nodes: list[Node], package: str, activity: str,
                exact: bool = False) -> str:
    parts = []
    for node in nodes:
        if not node.visible:
            continue
        # Status-bar / IME nodes change on their own (signal, clock,
        # clipboard toast) and would mint duplicate states forever.
        if "systemui" in node.package or "inputmethod" in node.package:
            continue
        x1, y1, x2, y2 = (v // 40 for v in node.bounds)
        part = (node.resource_id, normalize(node.desc), node.class_name,
                node.clickable, node.scrollable, x1, y1, x2, y2)
        if exact:
            part += (normalize(node.text),)
        parts.append(part)
    payload = repr((package, activity, sorted(set(parts)))).encode()
    return hashlib.sha1(payload).hexdigest()[:12]


# ------------------------------------------------------------------- actions

@dataclass
class Action:
    kind: str                      # tap | fill_form | scroll | swipe | tap_xy
    key: str
    label: str
    score: int
    xy: tuple[int, int] | None = None
    swipe_to: tuple[int, int] | None = None
    fields: list[Node] = field(default_factory=list)


def classify_field(node: Node) -> str:
    """Dummy value for an editable field, from its semantics."""
    hint = normalize(f"{node.text} {node.desc} {node.resource_id}")
    if node.password or "password" in hint or "pin" in hint:
        return "TestPass123!"
    if "email" in hint or "e-mail" in hint or "posta" in hint:
        return "test@example.com"
    if "phone" in hint or "telefono" in hint or "mobile" in hint:
        return "+15550101234"
    if "name" in hint or "nome" in hint or "username" in hint or "utente" in hint:
        return "Test User"
    if "date" in hint or "data" in hint or "birth" in hint:
        return "01/01/1990"
    if "search" in hint or "cerca" in hint:
        return "test"
    if any(w in hint for w in ("amount", "price", "importo", "budget", "quantity", "quantità")):
        return "100"
    if any(w in hint for w in ("code", "otp", "codice")):
        return "123456"
    return "Test"


def score_label(label: str, node: Node, screen_h: int) -> int:
    low = normalize(label)
    score = 10
    if label:
        score += 20
    else:
        score -= 10
    if any(low == w or low.startswith(w + " ") for w in CTA_STRONG):
        score += 80
    elif any(w in low for w in CTA_WEAK):
        score += 30
    if any(w in low for w in LOGIN_PENALTY):
        score -= 35
    if screen_h and node.center[1] > 0.88 * screen_h:
        score += 55                      # bottom navigation / pinned CTA
    if "more options" in low or "overflow" in low:
        score -= 20
    return score


def enumerate_actions(nodes: list[Node], screen_w: int, screen_h: int
                      ) -> tuple[list[Action], list[str]]:
    """Return (candidate actions sorted by score, denylisted labels seen)."""
    actions: dict[str, Action] = {}
    blocked: list[str] = []

    fields = [n for n in nodes if n.editable and n.enabled and n.visible]
    empty_fields = [n for n in fields
                    if not n.text or normalize(n.text) in
                    {normalize(classify_field(n))} or
                    any(w in normalize(n.text) for w in
                        ("name", "email", "password", "search", "nome", "cerca"))]
    if fields and empty_fields:
        actions["fill_form"] = Action(
            kind="fill_form", key="fill_form",
            label=f"fill {len(empty_fields)} field(s)", score=120,
            fields=empty_fields)

    for node in nodes:
        if not node.visible or not node.enabled:
            continue
        label = node.label()
        if node.scrollable and node.height > 200:
            key = f"scroll:{node.identity()}"
            x1, y1, x2, y2 = node.bounds
            actions.setdefault(key, Action(
                kind="scroll", key=key, label=f"scroll {label or node.class_name}",
                score=25, xy=((x1 + x2) // 2, int(y1 + 0.75 * node.height)),
                swipe_to=((x1 + x2) // 2, int(y1 + 0.30 * node.height))))
        if not (node.clickable or node.checkable) or node.editable:
            continue
        if node.width < 24 or node.height < 24:
            continue
        if not label and screen_w and screen_h \
                and node.width > 0.8 * screen_w and node.height > 0.5 * screen_h:
            continue                    # unlabelled root container
        if is_denylisted(label) or is_denylisted(node.resource_id):
            if label and label not in blocked:
                blocked.append(label)
            continue
        key = f"tap:{node.identity()}"
        score = score_label(label, node, screen_h)
        if node.checkable and not node.checked:
            score += 15
        existing = actions.get(key)
        if existing is None or score > existing.score:
            actions[key] = Action(kind="tap", key=key, label=label or node.class_name,
                                  score=score, xy=node.center)

    if not actions and screen_w and screen_h:
        # Opaque screen: no accessibility affordances. A few coordinate
        # gestures, once each, then we flag it and move on.
        actions["swipe_left"] = Action(
            kind="swipe", key="swipe_left", label="swipe left (opaque)", score=5,
            xy=(int(screen_w * 0.8), screen_h // 2),
            swipe_to=(int(screen_w * 0.2), screen_h // 2))
        actions["swipe_up"] = Action(
            kind="swipe", key="swipe_up", label="swipe up (opaque)", score=4,
            xy=(screen_w // 2, int(screen_h * 0.75)),
            swipe_to=(screen_w // 2, int(screen_h * 0.35)))
        actions["tap_bottom"] = Action(
            kind="tap_xy", key="tap_bottom", label="tap bottom centre (opaque)",
            score=3, xy=(screen_w // 2, int(screen_h * 0.92)))

    return sorted(actions.values(), key=lambda a: -a.score), blocked


# -------------------------------------------------------------------- device

def adb(*args: str, timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(["adb", *args], capture_output=True, text=True,
                          timeout=timeout)


def parse_foreground(dumpsys_text: str) -> tuple[str, str]:
    """Extract (package, activity) from dumpsys output.

    uiautomator2's current_app() can return an empty package on some
    images/API levels, so the explorer falls back to parsing
    `dumpsys activity activities` / `dumpsys window windows` itself.
    """
    patterns = [
        r"topResumedActivity=ActivityRecord\{[^}]*?\s([\w.]+)/([\w.$]+)",
        r"mResumedActivity: ActivityRecord\{[^}]*?\s([\w.]+)/([\w.$]+)",
        r"mCurrentFocus=Window\{[^}]*?\s([\w.]+)/([\w.$]+)\}",
        r"^\s*ACTIVITY ([\w.]+)/([\w.$]+)\s",
    ]
    for pattern in patterns:
        m = re.search(pattern, dumpsys_text, re.MULTILINE)
        if m:
            package, activity = m.group(1), m.group(2)
            if activity.startswith("."):
                activity = package + activity
            return package, activity
    return "", ""


class Device:
    def __init__(self) -> None:
        import uiautomator2 as u2  # deferred: unit tests import policy only
        self.d = u2.connect()
        self.d.implicitly_wait(2.0)
        info = self.d.info
        self.screen_w = int(info.get("displayWidth", 1080))
        self.screen_h = int(info.get("displayHeight", 2400))

    def hierarchy(self) -> str:
        try:
            return self.d.dump_hierarchy(compressed=False)
        except Exception:
            return ""

    def current(self) -> tuple[str, str]:
        try:
            cur = self.d.current_app()
            if cur.get("package"):
                return cur["package"], cur.get("activity", "")
        except Exception:
            pass
        for args in (("shell", "dumpsys", "activity", "activities"),
                     ("shell", "dumpsys", "window", "windows")):
            try:
                proc = adb(*args, timeout=20)
                package, activity = parse_foreground(proc.stdout)
                if package:
                    return package, activity
            except Exception:
                continue
        return "", ""

    def screenshot(self, path: Path) -> bool:
        try:
            self.d.screenshot(str(path))
            return path.is_file() and path.stat().st_size > 0
        except Exception:
            proc = subprocess.run(["adb", "exec-out", "screencap", "-p"],
                                  capture_output=True, timeout=30)
            if proc.returncode == 0 and proc.stdout:
                path.write_bytes(proc.stdout)
                return True
            return False

    def tap(self, xy: tuple[int, int]) -> None:
        self.d.click(*xy)

    def swipe(self, start: tuple[int, int], end: tuple[int, int]) -> None:
        self.d.swipe(start[0], start[1], end[0], end[1], duration=0.25)

    def back(self) -> None:
        self.d.press("back")

    def fill(self, node: Node, value: str) -> None:
        self.d.click(*node.center)
        time.sleep(0.4)
        try:
            self.d.send_keys(value, clear=True)
        except Exception:
            adb("shell", "input", "text", value.replace(" ", "%s"))
        time.sleep(0.3)


# ------------------------------------------------------------------ explorer

@dataclass
class State:
    fp: str
    exact_fp: str
    package: str
    activity: str
    nodes: list[Node]
    xml: str
    opaque: bool = False


class Explorer:
    def __init__(self, device: Device, package: str, activity: str | None,
                 out: Path, max_actions: int, max_screenshots: int,
                 time_budget: int, info: dict,
                 reserve_for_phases: bool = False) -> None:
        self.dev = device
        self.package = package
        self.activity = activity
        self.out = out
        self.max_actions = max_actions
        self.max_screenshots = max_screenshots
        self.deadline = time.time() + time_budget
        # Keep the last fifth of the budget for deep-link/exported phases.
        self.explore_deadline = self.deadline - (0.2 * time_budget
                                                 if reserve_for_phases else 0)
        self.info = info
        self.shots_dir = out / "screenshots"
        self.xml_dir = out / "hierarchies"
        self.shots_dir.mkdir(parents=True, exist_ok=True)
        self.xml_dir.mkdir(parents=True, exist_ok=True)
        self.states: dict[str, dict] = {}
        self.exact_counts: dict[str, int] = {}
        self.edges: list[dict] = []
        self.tried: set[tuple[str, str]] = set()
        self.scroll_counts: dict[tuple[str, str], int] = {}
        self.blocked_seen: list[dict] = []
        self.findings: list[str] = []
        self.screenshots = 0
        self.actions_done = 0
        self.pending_edge: dict | None = None
        self.initial_fp: str | None = None
        self.exhausted: set[str] = set()
        self.seen_exact: set[str] = set()

    # -- app control ----------------------------------------------------
    def launch(self) -> None:
        if self.activity:
            adb("shell", "am", "start", "-n", f"{self.package}/{self.activity}")
        else:
            adb("shell", "monkey", "-p", self.package,
                "-c", "android.intent.category.LAUNCHER", "1")
        time.sleep(2.5)

    def force_stop(self) -> None:
        adb("shell", "am", "force-stop", self.package)
        time.sleep(0.5)

    def grant_permissions(self) -> None:
        for perm in self.info.get("permissions", []):
            adb("shell", "pm", "grant", self.package, perm, timeout=15)

    # -- state capture ----------------------------------------------------
    def capture(self, settle: bool = True) -> State:
        xml, nodes, package, activity = "", [], "", ""
        last_fp, stable = None, 0
        attempts = 5 if settle else 1
        for _ in range(attempts):
            xml = self.dev.hierarchy()
            nodes = parse_hierarchy(xml)
            package, activity = self.dev.current()
            if not package and nodes:
                # Last resort: the dominant package in the hierarchy itself.
                counts: dict[str, int] = {}
                for node in nodes:
                    if node.package and "systemui" not in node.package \
                            and "inputmethod" not in node.package:
                        counts[node.package] = counts.get(node.package, 0) + 1
                if counts:
                    package = max(counts, key=counts.get)
            fp = fingerprint(nodes, package, activity)
            if fp == last_fp:
                stable += 1
                if stable >= 1:
                    break
            else:
                last_fp, stable = fp, 0
            time.sleep(0.7)
        fp = fingerprint(nodes, package, activity)
        exact = fingerprint(nodes, package, activity, exact=True)
        clickable = any(n.clickable and n.visible for n in nodes)
        state = State(fp, exact, package, activity, nodes, xml,
                      opaque=package == self.package and not clickable)
        self._record(state)
        return state

    def _record(self, state: State) -> None:
        if self.initial_fp is None and state.package == self.package:
            self.initial_fp = state.fp
        if self.pending_edge is not None:
            self.pending_edge["to"] = state.fp
            self.edges.append(self.pending_edge)
            self.pending_edge = None
        is_new = state.fp not in self.states
        exact_new = self.exact_counts.get(state.fp, 0) < 3 and \
            state.exact_fp not in self.seen_exact
        self.seen_exact.add(state.exact_fp)
        if state.package != self.package and state.package not in SYSTEM_PACKAGES:
            return                      # external app: graph note only
        if (is_new or exact_new) and self.screenshots < self.max_screenshots:
            self.screenshots += 1
            stem = f"{self.screenshots:03d}_{state.fp}_{_safe(state.activity)}"
            shot = self.shots_dir / f"{stem}.png"
            if self.dev.screenshot(shot):
                (self.xml_dir / f"{stem}.xml").write_text(state.xml, encoding="utf-8")
                self.exact_counts[state.fp] = self.exact_counts.get(state.fp, 0) + 1
                if is_new:
                    labels = [n.label() for n in state.nodes
                              if n.own_label() and "systemui" not in n.package][:20]
                    self.states[state.fp] = {
                        "activity": state.activity, "package": state.package,
                        "screenshot": f"screenshots/{stem}.png",
                        "exact_fp": state.exact_fp, "opaque": state.opaque,
                        "labels": labels,
                    }
                print(f"[{self.screenshots}] {state.activity} fp={state.fp} "
                      f"{'opaque ' if state.opaque else ''}-> {shot.name}", flush=True)

    # -- dialogs ----------------------------------------------------------
    def handle_dialog(self, state: State) -> bool:
        """Permission / crash / destructive-confirmation dialogs. True if handled."""
        labels = [n.label() for n in state.nodes if n.label()]
        joined = " ".join(labels)
        clickables = [n for n in state.nodes if n.clickable and n.visible and n.enabled]

        if CRASH_TEXT.search(joined):
            self.findings.append(f"crash/ANR dialog: {joined[:160]}")
            for word in ("close app", "close", "wait", "ok"):
                for node in clickables:
                    if normalize(node.label()) == word:
                        self.dev.tap(node.center)
                        time.sleep(1.5)
                        self.launch()
                        return True
            self.launch()
            return True

        if state.package in SYSTEM_PACKAGES:
            for word in ("while using the app", "allow", "only this time", "ok"):
                for node in clickables:
                    if normalize(node.label()) == word:
                        print(f"system dialog: tapping {node.label()!r}", flush=True)
                        self.dev.tap(node.center)
                        time.sleep(1.2)
                        return True
            return False

        # In-app confirmation whose body is destructive: choose the safe side.
        if any(is_denylisted(text) for text in labels):
            for node in clickables:
                if normalize(node.label()) in CANCEL_WORDS:
                    print(f"destructive dialog: tapping {node.label()!r}", flush=True)
                    self.dev.tap(node.center)
                    time.sleep(1.0)
                    return True
        return False

    # -- actions ------------------------------------------------------------
    def perform(self, state: State, action: Action) -> None:
        print(f"action {self.actions_done + 1}: {action.kind} {action.label!r} "
              f"(score {action.score})", flush=True)
        self.pending_edge = {"from": state.fp, "action": action.key,
                             "label": action.label, "to": None}
        if action.kind == "fill_form":
            for node in action.fields:
                value = classify_field(node)
                for _attempt in range(2):
                    self.dev.fill(node, value)
                    nodes = parse_hierarchy(self.dev.hierarchy())
                    if any(normalize(n.text) == normalize(value) for n in nodes):
                        break
                    print(f"fill retry: {value!r} not present yet", flush=True)
            # Hide the keyboard only if it is actually up; a stray Back
            # would navigate away from the form.
            nodes = parse_hierarchy(self.dev.hierarchy())
            if any("inputmethod" in n.package for n in nodes):
                self.dev.back()
                time.sleep(0.6)
        elif action.kind in {"scroll", "swipe"} and action.xy and action.swipe_to:
            self.dev.swipe(action.xy, action.swipe_to)
            time.sleep(1.0)
        elif action.xy:
            self.dev.tap(action.xy)
            time.sleep(1.4)
        self.actions_done += 1

    def untried_actions(self, state: State) -> list[Action]:
        actions, blocked = enumerate_actions(
            state.nodes, self.dev.screen_w, self.dev.screen_h)
        for label in blocked:
            entry = {"state": state.fp, "label": label}
            if entry not in self.blocked_seen:
                self.blocked_seen.append(entry)
        result = []
        for action in actions:
            if action.kind == "scroll":
                count = self.scroll_counts.get((state.fp, action.key), 0)
                if count < 3:
                    result.append(action)
            elif (state.fp, action.key) not in self.tried:
                result.append(action)
        return result

    def mark_tried(self, state: State, action: Action) -> None:
        if action.kind == "scroll":
            key = (state.fp, action.key)
            self.scroll_counts[key] = self.scroll_counts.get(key, 0) + 1
            if self.scroll_counts[key] >= 3:
                self.tried.add(key)
        else:
            self.tried.add((state.fp, action.key))

    # -- backtracking ---------------------------------------------------------
    def path_to(self, target_fp: str) -> list[dict] | None:
        """Shortest recorded action path from the initial state (BFS on UTG)."""
        if self.initial_fp is None:
            return None
        if target_fp == self.initial_fp:
            return []
        queue: list[tuple[str, list[dict]]] = [(self.initial_fp, [])]
        seen = {self.initial_fp}
        while queue:
            fp, path = queue.pop(0)
            for edge in self.edges:
                if edge["from"] == fp and edge["to"] and edge["to"] not in seen:
                    new_path = path + [edge]
                    if edge["to"] == target_fp:
                        return new_path
                    seen.add(edge["to"])
                    queue.append((edge["to"], new_path))
        return None

    def replay_to(self, target_fp: str) -> bool:
        path = self.path_to(target_fp)
        if path is None:
            return False
        self.force_stop()
        self.launch()
        for edge in path:
            state = self.capture()
            actions, _ = enumerate_actions(state.nodes, self.dev.screen_w,
                                           self.dev.screen_h)
            match = next((a for a in actions if a.key == edge["action"]), None)
            if match is None:
                # Identity drifted (scroll position, dynamic label): match label.
                match = next((a for a in actions
                              if normalize(a.label) == normalize(edge["label"])), None)
            if match is None:
                return False
            self.perform(state, match)
        return self.capture().fp == target_fp

    def state_has_untried(self, fp: str) -> bool:
        # We only know a state's actions while standing in it; approximate with
        # the graph: a state is exhausted when every outgoing edge action is
        # tried and it was visited after its last new action. The explorer
        # records exhaustion explicitly in `exhausted`.
        return fp not in self.exhausted

    # -- main loop --------------------------------------------------------------
    def explore(self) -> None:
        self.grant_permissions()
        self.launch()
        consecutive_backs = 0
        consecutive_external = 0
        while self.actions_done < self.max_actions \
                and time.time() < self.explore_deadline:
            state = self.capture()
            if self.handle_dialog(state):
                continue
            if state.package != self.package:
                consecutive_external += 1
                print(f"external foreground {state.package!r}; returning", flush=True)
                if self.pending_edge:
                    self.pending_edge["external"] = state.package
                if consecutive_external > 12:
                    self.findings.append(
                        f"could not return to {self.package}; "
                        f"foreground stuck at {state.package!r}")
                    break
                self.dev.back()
                time.sleep(1.0)
                if self.dev.current()[0] != self.package:
                    self.launch()
                continue
            consecutive_external = 0
            actions = self.untried_actions(state)
            if actions:
                consecutive_backs = 0
                action = actions[0]
                self.mark_tried(state, action)
                self.perform(state, action)
                continue
            self.exhausted.add(state.fp)
            if consecutive_backs < 4:
                consecutive_backs += 1
                print("no untried actions; Back", flush=True)
                self.pending_edge = {"from": state.fp, "action": "back",
                                     "label": "Back", "to": None}
                self.dev.back()
                time.sleep(1.2)
                continue
            # Back is not making progress: replay to a non-exhausted state.
            candidates = [fp for fp in self.states if fp not in self.exhausted]
            progressed = False
            for candidate in candidates:
                if self.replay_to(candidate):
                    progressed = True
                    consecutive_backs = 0
                    break
                self.exhausted.add(candidate)
            if not progressed:
                print("exploration exhausted", flush=True)
                break
        self.capture()

    # -- direct-entry phases ------------------------------------------------------
    def deep_link_phase(self, cap: int = 10) -> None:
        links = self.info.get("deep_links", [])[:cap]
        for link in links:
            if time.time() > self.deadline:
                return
            url = link["url"]
            print(f"deep link: {url}", flush=True)
            self.force_stop()
            adb("shell", "am", "start", "-a", "android.intent.action.VIEW",
                "-d", url, "-p", self.package)
            time.sleep(2.5)
            state = self.capture()
            if state.package != self.package:
                self.findings.append(f"deep link left app: {url} -> {state.package}")
            self.handle_dialog(state)

    def exported_activity_phase(self, cap: int = 20) -> None:
        names = [n for n in self.info.get("exported_activities", [])
                 if not is_denylisted(n)][:cap]
        for name in names:
            if time.time() > self.deadline:
                return
            print(f"exported activity: {name}", flush=True)
            self.force_stop()
            adb("shell", "am", "start", "-n", f"{self.package}/{name}")
            time.sleep(2.5)
            state = self.capture()
            if state.package != self.package:
                self.findings.append(f"exported activity left app: {name}")
            self.handle_dialog(state)

    # -- report ---------------------------------------------------------------------
    def write_report(self) -> dict:
        graph = {
            "package": self.package,
            "framework": self.info.get("framework"),
            "states": self.states,
            "edges": self.edges,
            "blocked_denylisted": self.blocked_seen,
            "findings": self.findings,
            "actions_done": self.actions_done,
            "screenshots": self.screenshots,
        }
        (self.out / "graph.json").write_text(
            json.dumps(graph, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        lines = [
            f"# Screenshot exploration: {self.package}",
            "",
            f"- Framework (static): {self.info.get('framework')} "
            f"({self.info.get('framework_confidence', self.info.get('confidence', '?'))})",
            f"- Unique states: {len(self.states)}",
            f"- Screenshots: {self.screenshots}",
            f"- Actions performed: {self.actions_done}",
            f"- Denylisted elements seen, not tapped: {len(self.blocked_seen)}",
            "",
            "## States",
            "",
        ]
        for fp, state in self.states.items():
            labels = ", ".join(state["labels"][:6])
            lines.append(f"- `{fp}` {state['activity']} "
                         f"[{state['screenshot']}]({state['screenshot']})"
                         f"{' (opaque)' if state['opaque'] else ''} — {labels}")
        if self.blocked_seen:
            lines += ["", "## Denylisted (seen, not tapped)", ""]
            lines += [f"- {label}" for label in
                      dict.fromkeys(b["label"] for b in self.blocked_seen)]
        if self.findings:
            lines += ["", "## Findings", ""] + [f"- {f}" for f in self.findings]
        (self.out / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        return graph


def _safe(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", text or "unknown")[-60:]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--info", type=Path, required=True,
                        help="apk-info.json from apk_info.py")
    parser.add_argument("--out", type=Path, default=Path("out"))
    parser.add_argument("--max-actions", type=int, default=120)
    parser.add_argument("--max-screenshots", type=int, default=60)
    parser.add_argument("--time-budget", type=int, default=600)
    parser.add_argument("--deep-links", action="store_true")
    parser.add_argument("--exported-activities", action="store_true")
    args = parser.parse_args(argv)

    info = json.loads(args.info.read_text(encoding="utf-8"))
    package = info.get("package")
    if not package:
        print("apk-info.json has no package; cannot explore", file=sys.stderr)
        return 2
    args.out.mkdir(parents=True, exist_ok=True)
    explorer = Explorer(Device(), package, info.get("launchable_activity"),
                        args.out, args.max_actions, args.max_screenshots,
                        args.time_budget, info,
                        reserve_for_phases=args.deep_links
                        or args.exported_activities)
    try:
        explorer.explore()
        if args.deep_links:
            explorer.deep_link_phase()
        if args.exported_activities:
            explorer.exported_activity_phase()
    finally:
        graph = explorer.write_report()
    print(f"done: {graph['screenshots']} screenshots, "
          f"{len(graph['states'])} states, {graph['actions_done']} actions")
    return 0 if graph["screenshots"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
