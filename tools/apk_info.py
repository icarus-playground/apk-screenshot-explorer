#!/usr/bin/env python3
"""Static reconnaissance for an unknown APK.

Cheap, robust tier only: ZIP listing + aapt2 badging + apkanalyzer manifest.
Everything here is a *prior* for the runtime explorer, never ground truth:
the manifest declares components and deep links, but it cannot tell us the
real screen graph, login walls, or required intent extras.

Meta-data *values* are deliberately never emitted (they routinely contain
API keys, and this tool is designed to run in a public repo whose artifacts
are public). Only meta-data names are recorded.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path
from xml.etree import ElementTree

ANDROID_NS = "{http://schemas.android.com/apk/res/android}"

CTA_HINTS = [
    "get started", "continue", "next", "skip", "allow", "log in", "sign in",
    "sign up", "create account", "guest", "restore", "sample", "agree",
    "accept", "done", "finish", "start", "welcome", "onboarding",
    "inizia", "continua", "avanti", "salta", "consenti", "accedi",
    "registrati", "ospite", "accetta", "fine", "benvenuto",
]


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def find_sdk_tool(name: str) -> str | None:
    """Locate an Android SDK tool without assuming PATH."""
    roots = [os.environ.get("ANDROID_HOME"), os.environ.get("ANDROID_SDK_ROOT"),
             str(Path.home() / "Android" / "Sdk"), "/usr/lib/android-sdk"]
    for root in roots:
        if not root:
            continue
        rootp = Path(root)
        candidates: list[Path] = []
        build_tools = rootp / "build-tools"
        if build_tools.is_dir():
            candidates += [d / name for d in sorted(build_tools.iterdir(), reverse=True)]
        candidates += [
            rootp / "cmdline-tools" / "latest" / "bin" / name,
            rootp / "tools" / "bin" / name,
            rootp / "platform-tools" / name,
        ]
        for cand in candidates:
            if cand.is_file() and os.access(cand, os.X_OK):
                return str(cand)
    from shutil import which
    return which(name)


def run_tool(args: list[str], timeout: int = 120) -> str:
    try:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return proc.stdout or ""


# ---------------------------------------------------------------- ZIP tier

def zip_facts(names: list[str]) -> dict:
    abis = sorted({n.split("/")[1] for n in names
                   if n.startswith("lib/") and n.endswith(".so") and n.count("/") >= 2})
    dex = sorted(n for n in names if re.fullmatch(r"classes\d*\.dex", n))
    layouts = sorted({Path(n).stem for n in names
                      if n.startswith("res/layout") and n.endswith(".xml")})
    menus = sorted({Path(n).stem for n in names
                    if n.startswith("res/menu") and n.endswith(".xml")})
    nav = sorted({Path(n).stem for n in names
                  if n.startswith("res/navigation") and n.endswith(".xml")})
    return {
        "abis": abis,
        "dex_files": dex,
        "native_libs": sorted(n for n in names if n.endswith(".so"))[:200],
        "layout_names": layouts[:200],
        "menu_names": menus[:100],
        "navigation_names": nav[:100],
        "has_resources_arsc": "resources.arsc" in names,
        "entry_count": len(names),
    }


def detect_framework(names: list[str]) -> dict:
    """Score framework fingerprints; require the core runtime, not one stray file."""
    name_set = set(names)
    basenames = {Path(n).name for n in names}

    def has(*needles: str) -> bool:
        return any(n in name_set or n in basenames for n in needles)

    def prefix(p: str) -> bool:
        return any(n.startswith(p) for n in names)

    signals: dict[str, list[str]] = {}

    def add(framework: str, signal: str, present: bool) -> None:
        if present:
            signals.setdefault(framework, []).append(signal)

    add("flutter", "libflutter.so", has("libflutter.so"))
    add("flutter", "libapp.so", has("libapp.so"))
    add("flutter", "assets/flutter_assets/", prefix("assets/flutter_assets/"))
    add("react-native", "index.android.bundle", has("index.android.bundle"))
    add("react-native", "libreactnativejni.so", has("libreactnativejni.so"))
    add("react-native", "libhermes.so", has("libhermes.so"))
    add("unity", "libunity.so", has("libunity.so"))
    add("unity", "libil2cpp.so", has("libil2cpp.so"))
    add("unity", "global-metadata.dat", has("global-metadata.dat"))
    add("cordova", "assets/www/cordova.js", has("assets/www/cordova.js"))
    add("cordova", "assets/www/index.html", has("assets/www/index.html"))
    add("capacitor", "capacitor.config.json", has("capacitor.config.json"))
    add("capacitor", "assets/public/index.html", has("assets/public/index.html"))
    add("xamarin", "libmonodroid.so", has("libmonodroid.so"))
    add("xamarin", "assemblies/", prefix("assemblies/"))
    add("unreal", "libUE4.so/libUnreal.so", has("libUE4.so", "libUnreal.so"))
    add("godot", "libgodot_android.so", has("libgodot_android.so"))

    ranked = sorted(signals.items(), key=lambda kv: len(kv[1]), reverse=True)
    framework = "native-or-compose"
    confidence = "low"
    if ranked and len(ranked[0][1]) >= 2:
        framework, confidence = ranked[0][0], "high"
    elif ranked:
        framework, confidence = ranked[0][0], "medium"
    opaque = framework in {"unity", "unreal", "godot", "cordova", "capacitor"}
    return {"framework": framework, "confidence": confidence,
            "signals": signals, "accessibility_tree_expected": not opaque}


def abi_compatibility(abis: list[str]) -> dict:
    """GitHub x86_64 google_apis images: native x86_64, ARM64 via translation,
    no 32-bit ARM/x86 translation."""
    if not abis:
        return {"status": "ok", "reason": "no native libraries"}
    if "x86_64" in abis:
        return {"status": "ok", "reason": "x86_64 native libraries present"}
    if "arm64-v8a" in abis:
        return {"status": "translated",
                "reason": "arm64-v8a only; runs via libndk_translation on google_apis x86_64"}
    return {"status": "unsupported",
            "reason": f"only {', '.join(abis)} native libraries; no 32-bit translation on modern x86_64 images"}


# --------------------------------------------------------------- badging tier

def parse_badging(text: str) -> dict:
    info: dict = {"permissions": [], "features": []}
    m = re.search(r"package: name='([^']*)' versionCode='([^']*)' versionName='([^']*)'", text)
    if m:
        info.update(package=m.group(1), version_code=m.group(2), version_name=m.group(3))
    for key, pattern in [
        ("min_sdk", r"sdkVersion:'(\d+)'"),
        ("target_sdk", r"targetSdkVersion:'(\d+)'"),
        ("label", r"application-label:'([^']*)'"),
        ("launchable_activity", r"launchable-activity: name='([^']*)'"),
    ]:
        m = re.search(pattern, text)
        if m:
            info[key] = int(m.group(1)) if key.endswith("_sdk") else m.group(1)
    info["permissions"] = re.findall(r"uses-permission: name='([^']*)'", text)
    info["features"] = re.findall(r"uses-feature: name='([^']*)'", text)
    m = re.search(r"native-code: (.+)", text)
    if m:
        info["native_code"] = re.findall(r"'([^']*)'", m.group(1))
    info["debuggable"] = "application-debuggable" in text
    return info


# -------------------------------------------------------------- manifest tier

def _attr(elem, name: str) -> str | None:
    return elem.get(f"{ANDROID_NS}{name}") or elem.get(name)


def _resolve(package: str, name: str | None) -> str | None:
    if not name:
        return None
    if name.startswith("."):
        return package + name
    if "." not in name:
        return f"{package}.{name}"
    return name


def parse_manifest(xml_text: str) -> dict:
    result: dict = {
        "activities": [], "services": [], "receivers": [], "providers": [],
        "deep_links": [], "meta_data_names": [], "application_class": None,
    }
    if not xml_text.strip():
        return result
    try:
        root = ElementTree.fromstring(xml_text)
    except ElementTree.ParseError:
        result["manifest_parse_error"] = True
        return result
    package = root.get("package", "")
    result["package"] = package
    app = root.find("application")
    if app is None:
        return result
    result["application_class"] = _resolve(package, _attr(app, "name"))
    result["meta_data_names"] = sorted(
        filter(None, (_attr(md, "name") for md in app.findall("meta-data"))))

    aliases = {}
    for alias in app.findall("activity-alias"):
        aliases[_resolve(package, _attr(alias, "name"))] = _resolve(
            package, _attr(alias, "targetActivity"))

    for tag, key in [("activity", "activities"), ("service", "services"),
                     ("receiver", "receivers"), ("provider", "providers")]:
        for elem in app.findall(tag):
            name = _resolve(package, _attr(elem, "name"))
            filters = elem.findall("intent-filter")
            exported_raw = _attr(elem, "exported")
            if exported_raw is not None:
                exported = exported_raw.lower() == "true"
            elif tag == "provider":
                exported = False
            else:
                exported = bool(filters)
            entry = {
                "name": name,
                "exported": exported,
                "permission": _attr(elem, "permission"),
                "intent_filters": [],
            }
            if tag == "provider":
                entry["authorities"] = _attr(elem, "authorities")
            for filt in filters:
                actions = [_attr(a, "name") for a in filt.findall("action")]
                categories = [_attr(c, "name") for c in filt.findall("category")]
                datas = []
                for data in filt.findall("data"):
                    datas.append({k: _attr(data, k) for k in
                                  ("scheme", "host", "port", "path", "pathPrefix",
                                   "pathPattern") if _attr(data, k)})
                entry["intent_filters"].append(
                    {"actions": actions, "categories": categories, "data": datas})
                if (tag == "activity" and "android.intent.action.VIEW" in actions
                        and "android.intent.category.BROWSABLE" in categories):
                    for url in _deep_link_candidates(datas):
                        result["deep_links"].append(
                            {"activity": name, "url": url,
                             "auto_verify": _attr(filt, "autoVerify") == "true"})
            result[key].append(entry)
    result["activity_aliases"] = aliases
    # Dedupe deep links, keep order.
    seen, links = set(), []
    for link in result["deep_links"]:
        if link["url"] not in seen:
            seen.add(link["url"])
            links.append(link)
    result["deep_links"] = links[:100]
    return result


def _deep_link_candidates(datas: list[dict]) -> list[str]:
    """Reconstruct candidate URLs. Android merges all <data> in a filter, so
    every scheme x host x path combination matches; these are candidates."""
    schemes = sorted({d["scheme"] for d in datas if d.get("scheme")})
    hosts = sorted({d["host"] for d in datas if d.get("host")})
    paths = sorted({d.get(k) for d in datas
                    for k in ("path", "pathPrefix", "pathPattern") if d.get(k)})
    urls = []
    for scheme in schemes:
        if scheme in {"http", "https"} and not hosts:
            continue
        for host in hosts or [""]:
            host = host.replace("*.", "www.")
            for path in paths or [""]:
                path = re.sub(r"\.\*|\\.", "", path)
                path = re.sub(r"\{[^}]*\}|:[A-Za-z_][\w]*", "1", path)
                url = f"{scheme}://{host}{path}" if host else f"{scheme}://{path.lstrip('/')}"
                urls.append(url)
    return urls[:20]


# --------------------------------------------------------------- strings tier

def string_hints(apk: Path, aapt2: str | None) -> list[str]:
    """CTA-like string values predict onboarding/permission screens."""
    if not aapt2:
        return []
    text = run_tool([aapt2, "dump", "strings", str(apk)], timeout=180)
    hints: list[str] = []
    for line in text.splitlines():
        m = re.match(r"String #\d+: (.*)$", line.strip())
        value = (m.group(1) if m else line).strip().strip('"')
        low = value.lower()
        if 2 <= len(value) <= 60 and any(h == low or h in low for h in CTA_HINTS):
            if value not in hints:
                hints.append(value)
        if len(hints) >= 100:
            break
    return hints


# -------------------------------------------------------------------- driver

def inspect_apk(apk: Path) -> dict:
    info: dict = {
        "file": apk.name,
        "size_bytes": apk.stat().st_size,
        "sha256": sha256_of(apk),
    }
    try:
        with zipfile.ZipFile(apk) as zf:
            names = zf.namelist()
    except zipfile.BadZipFile:
        info["error"] = "not a ZIP/APK"
        return info
    info.update(zip_facts(names))
    info.update(detect_framework(names))
    info["abi_compatibility"] = abi_compatibility(info["abis"])

    aapt2 = find_sdk_tool("aapt2")
    apkanalyzer = find_sdk_tool("apkanalyzer")
    info["tools"] = {"aapt2": bool(aapt2), "apkanalyzer": bool(apkanalyzer)}
    if aapt2:
        info.update(parse_badging(run_tool([aapt2, "dump", "badging", str(apk)])))
    if apkanalyzer:
        manifest = parse_manifest(run_tool([apkanalyzer, "manifest", "print", str(apk)]))
        for key, value in manifest.items():
            info.setdefault(key, value) if key == "package" else info.update({key: value})
    info.setdefault("activities", [])
    info.setdefault("deep_links", [])
    info.setdefault("permissions", [])
    info["string_hints"] = string_hints(apk, aapt2)
    if info.get("launchable_activity") and info.get("package"):
        info["launchable_activity"] = _resolve(info["package"], info["launchable_activity"])
    info["exported_activities"] = [
        a["name"] for a in info["activities"]
        if a.get("exported") and a["name"] != info.get("launchable_activity")]
    return info


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("apk", type=Path)
    parser.add_argument("--out", type=Path, help="write JSON here (default: stdout)")
    args = parser.parse_args(argv)
    if not args.apk.is_file():
        print(f"APK not found: {args.apk}", file=sys.stderr)
        return 2
    info = inspect_apk(args.apk)
    payload = json.dumps(info, indent=2, ensure_ascii=False)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(payload + "\n", encoding="utf-8")
        print(f"{info.get('package', '?')} {info.get('version_name', '')} "
              f"framework={info.get('framework')} abis={','.join(info.get('abis', [])) or 'none'} "
              f"launch={info.get('launchable_activity')} "
              f"deep_links={len(info.get('deep_links', []))} "
              f"exported={len(info.get('exported_activities', []))}")
    else:
        print(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
