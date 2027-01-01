# apk-screenshot-explorer

Gather screenshots from an unknown Android app, given only its APK, on a
GitHub Actions emulator. No per-app flow is written in advance: the setup
combines **static reconnaissance** of the APK with **heuristic GUI
exploration** at runtime, and uploads screenshots, view hierarchies, the
exploration graph, and diagnostics as a workflow artifact.

## Run it

```bash
# Built-in fixture app (onboarding, form, tabs, list, dialog, destructive
# buttons the explorer must not tap):
gh workflow run apk-screenshots.yml -f use_fixture=true

# Any APK by URL:
gh workflow run apk-screenshots.yml \
  -f apk_url=https://example.com/app.apk \
  -f apk_sha256=<expected-sha256>

# Watch and download the artifact:
gh run watch
gh run download <run-id> -n screenshots-<run-id>
```

Inputs: `apk_url` / `apk_path` / `use_fixture`, `apk_sha256`, `api_level`
(34/35/36), `target` (`google_apis` default), `max_actions`,
`max_screenshots`, `time_budget_seconds`, `deep_links` (default on),
`exported_activities` (default off), `offline`.

Artifact contents: `screenshots/*.png`, `hierarchies/*.xml` (same stems),
`summary.md`, `graph.json` (states, edges, denylisted elements, findings),
`apk-info.json`, `explore.log`, `install.txt`, `logcat.txt`, `getprop.txt`.

> **This repo is public, so its artifacts and logs are public.** Never run
> an APK whose screens contain credentials or personal data. For private
> apps, fork the workflow into a private repo (2,000 free Linux
> minutes/month) or publish only a sanitized build.

## How it understands an app it has never seen

### 1. Static recon (`tools/apk_info.py`) — priors, not ground truth

Cheap, robust extractions only (seconds, no decompilation):

- **ZIP listing** → native ABIs, dex count, layout/menu/navigation resource
  names, and a **framework fingerprint** (Flutter `libflutter.so` +
  `flutter_assets`, React Native bundle + Hermes, Unity IL2CPP, Cordova /
  Capacitor WebView, Xamarin, native/Compose). This predicts how good the
  accessibility tree will be before booting anything.
- **`aapt2 dump badging`** → package, version, min/target SDK, label,
  launchable activity, permissions, features, native-code ABIs.
- **`apkanalyzer manifest print`** → every declared component, the exported
  surface, and **deep links** reconstructed from intent-filters (candidate
  URLs; Android merges all `<data>` elements in a filter). Meta-data
  *values* are never emitted — they routinely contain API keys.
- **`aapt2 dump strings`** → CTA-like string values ("Get started", "Skip",
  "Log in", …) that predict onboarding/permission screens.

Preflight fails fast when the APK cannot run here: `minSdk` above the
emulator API, or 32-bit-only native libraries (`armeabi-v7a`/`x86` have no
translation on modern x86_64 images; `arm64-v8a`-only runs via
`libndk_translation` on the `google_apis` image).

What static analysis **cannot** tell us: the real screen graph, login
walls, required intent extras, server-driven UI, first-run consent. That
is why the flow is runtime-adaptive and static data only ranks candidates.

### 2. Runtime exploration (`tools/explore.py`) — the heuristic

Device layer is [uiautomator2](https://github.com/openatx/uiautomator2)
(warm on-device server, ~200 ms hierarchy dumps vs ~2 s for cold
`adb shell uiautomator dump`). The exploration policy is ours:

- **State fingerprinting, two levels** (DroidBot-style): a structural hash
  (resource-ids, content-descriptions, classes, clickability, quantized
  bounds; text stripped) dedupes list rows, clocks and balances; an exact
  hash (structural + normalized text) catches tab-content swaps, capped
  per structural state. Screenshot on novel state, after the hierarchy
  settles (two identical consecutive dumps).
- **Greedy DFS over a UI Transition Graph.** Actions are scored:
  form-fill > primary CTA / skip / allow > bottom-nav tabs > labelled
  controls > list items > scroll > icon-only. Login/restore are
  deprioritized in favour of guest/sample/skip paths. Backtrack with Back,
  verify against the graph, replay a recorded path when Back lands
  somewhere unexpected, relaunch as a last resort. Never `pm clear`
  mid-exploration — it would destroy onboarding progress just achieved.
- **Form filling from semantics:** fields are classified by
  hint/label/id/input type (email → `test@example.com`, name → `Test User`,
  amount → `100`, …) and filled before the CTA is tapped. Keyboard is
  hidden before screenshotting.
- **Permission dialogs** are pre-empted by granting manifest permissions
  at install (`adb install -g` + `pm grant`); a watcher still handles
  system dialogs, crash/ANR dialogs (recorded as findings), and external
  intents (browser/dialer/Play Store → Back, edge marked external).
- **Destructive-action avoidance:** a multilingual (EN/IT) denylist —
  delete, pay, buy, logout, call, send, transfer, elimina, paga, esci, …
  Denylisted elements are recorded in the graph as seen-not-tapped, never
  clicked. Confirmation dialogs default to Cancel/Keep. No long-press, no
  swipe-to-dismiss. Residual risk: unlabelled icon-only destructive
  buttons; mitigated by deprioritizing icon-only controls.
- **Scroll:** swipe inside each scrollable node's bounds, up to 3 times per
  state; the text-blind structural hash makes infinite feeds terminate.
- **Opaque screens** (Unity/WebView/canvas, empty accessibility tree):
  a small set of coordinate gestures, once each, flagged `opaque` in the
  report instead of looping.
- **Direct-entry phases** after the main walk: manifest deep links
  (default on) and exported activities (opt-in) are launched directly to
  reveal screens behind onboarding; crashes/redirects are captured and
  the walk moves on.

Budgets (`max_actions`, `max_screenshots`, `time_budget_seconds`) bound
every run; the graph records what was seen, tapped, blocked, and where
each action led, so coverage gaps are explicit rather than silent.

### 3. CI substrate

`reactivecircus/android-emulator-runner` on `ubuntu-latest` with the KVM
udev step, x86_64 `google_apis` image (GMS + ARM64 translation, unlike
`default` AOSP or the stripped `*_atd` images), Pixel 7 Pro profile,
animations disabled, cold boot (`-no-snapshot`) for determinism.
Public repo = unlimited Actions minutes.

Security: `workflow_dispatch` only (write access required), read-only
token, no secrets in the job, actions pinned to commit SHAs, inputs passed
via `env:` (never interpolated into shell), HTTPS-only APK download with
optional SHA-256 verification, GitHub-hosted ephemeral runners only —
never self-hosted for untrusted APKs.

## Fixture

`fixture/` is a tiny native app (onboarding, name/email form, tabs,
scrollable list, dialog, exported settings activity, `fixture://profile`
deep link, and Delete account / Delete item / Log out buttons) built with
SDK build-tools only — no Gradle (`scripts/build_fixture.sh`). It is the
deterministic smoke test: a good run screenshots welcome → form → feed →
detail → profile → settings → about, fills the form, cancels the dialog,
and reports the three destructive buttons as seen-not-tapped.

## Local development

```bash
python3 -m unittest discover -s tests -v   # policy + recon, no emulator
python3 tools/apk_info.py path/to/app.apk  # static recon only
```

## Limits

- Login walls, OTP, CAPTCHA, Play Integrity, and server-driven content
  bound coverage; the graph shows where exploration stopped and why.
- Flutter coverage depends on the semantics tree the app exposes;
  Unity/WebView/canvas screens get coordinate gestures only.
- Split APKs / AAB / XAPK are not accepted yet — pass a universal APK.
- One device profile and locale per run; add a matrix job if needed.
