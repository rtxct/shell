#!/usr/bin/env python3
"""File: scripts/audio/pavucontrol-manager.py.

Purpose: Complete PulseAudio / PipeWire (pactl, with native pw-dump + wpctl fallback)
         audio controller & telemetry provider powering the pavucontrol-equivalent
         floating sound window.
         Queries and controls Output Devices (sinks & ports), Input Devices (sources & ports),
         Playback Streams (sink-inputs & device routing), Recording Streams (source-outputs &
         device routing), and Sound Card Configuration (drivers & profiles).

CLI Usage:
  - status
  - set-sink-volume <sink> <pct>
  - set-sink-mute <sink> <1|0|toggle>
  - set-default-sink <sink>
  - set-sink-port <sink> <port>
  - set-source-volume <source> <pct>
  - set-source-mute <source> <1|0|toggle>
  - set-default-source <source>
  - set-source-port <source> <port>
  - set-sink-input-volume <index> <pct>
  - set-sink-input-mute <index> <1|0|toggle>
  - move-sink-input <index> <sink>
  - set-source-output-volume <index> <pct>
  - set-source-output-mute <index> <1|0|toggle>
  - move-source-output <index> <source>
  - set-card-profile <card> <profile>
"""

from __future__ import annotations

import json
import math
import shutil
import subprocess
import sys
from typing import Any

VIRTUAL_RECORDER_NAMES = {
    "quickshell peak detect",
    "pulseaudio volume control",
    "cava",
    "quickshell",
    ".quickshell-wrapped",
}


def has_pactl() -> bool:
    """Return True if the `pactl` binary is available on PATH."""
    return shutil.which("pactl") is not None


def run_pactl_json(args: list[str]) -> Any:
    """Execute `pactl -f json ...` and return parsed JSON or None on failure."""
    try:
        out = subprocess.check_output(
            ["pactl", "-f", "json", *args],
            text=True,
            stderr=subprocess.DEVNULL,
            errors="replace",
        )
        return json.loads(out)
    except Exception:
        return None


def run_pactl_cmd(args: list[str]) -> bool:
    """Execute a mutating `pactl` command."""
    try:
        subprocess.run(
            ["pactl", *args],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return True
    except Exception:
        return False


def run_pw_dump() -> list[dict[str, Any]] | None:
    """Execute `pw-dump` and return parsed PipeWire graph objects or None on failure."""
    try:
        out = subprocess.check_output(
            ["pw-dump"],
            text=True,
            stderr=subprocess.DEVNULL,
            errors="replace",
        )
        parsed = json.loads(out)
        return parsed if isinstance(parsed, list) else None
    except Exception:
        return None


def run_cli_cmd(args: list[str]) -> bool:
    """Execute a CLI command (`wpctl`, `pw-cli`, `pw-metadata`) quietly."""
    try:
        subprocess.run(
            args,
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return True
    except Exception:
        return False


def ratio_to_db(ratio: float) -> str:
    """Convert a linear/user volume ratio (0..1.5) to a human-readable dB label."""
    if ratio <= 0.0001:
        return "-inf dB"
    db = 20.0 * math.log10(ratio)
    if abs(db) < 0.005:
        db = 0.0
    return f"{db:.2f} dB"


def extract_volume(vol_dict: dict | None) -> tuple[float, int, str]:
    """Return (ratio 0..1.5, integer percent 0..150, dB label) from a pactl volume dict."""
    if not isinstance(vol_dict, dict) or not vol_dict:
        return 1.0, 100, "0.00 dB"
    pcts: list[int] = []
    db_str = ""
    for ch_data in vol_dict.values():
        if not isinstance(ch_data, dict):
            continue
        raw_pct = str(ch_data.get("value_percent", "100%")).strip().rstrip("%")
        try:
            pcts.append(int(float(raw_pct)))
        except ValueError:
            pass
        if not db_str and ch_data.get("db"):
            db_str = str(ch_data.get("db"))
    if not pcts:
        return 1.0, 100, db_str or "0.00 dB"
    avg_pct = int(round(sum(pcts) / len(pcts)))
    avg_pct = max(0, min(150, avg_pct))
    return round(avg_pct / 100.0, 2), avg_pct, db_str or "0.00 dB"


def extract_pw_node_volume(
    node_obj: dict[str, Any],
    device_obj: dict[str, Any] | None = None,
) -> tuple[float, int, str, bool]:
    """Extract (ratio, volume_pct, db_str, mute) from a PipeWire Node and its parent Device routes.

    PipeWire stores linear channelVolumes in `Props` (where 0.064 is 0.40^3 = 40% cubic volume).
    When a hardware route is active on the parent Device, its `Route.props` may also hold the
    active channelVolumes/mute state.
    """
    info = node_obj.get("info") if isinstance(node_obj.get("info"), dict) else {}
    props = info.get("props") if isinstance(info.get("props"), dict) else {}
    params = info.get("params") if isinstance(info.get("params"), dict) else {}

    mute: bool | None = None
    linear_vols: list[float] = []

    # 1. Check active Route on parent Device matching card.profile.device
    profile_dev = props.get("card.profile.device")
    if isinstance(device_obj, dict) and profile_dev is not None:
        dev_info = device_obj.get("info") if isinstance(device_obj.get("info"), dict) else {}
        dev_params = dev_info.get("params") if isinstance(dev_info.get("params"), dict) else {}
        for r in dev_params.get("Route") or []:
            if not isinstance(r, dict):
                continue
            r_devs = r.get("devices") if isinstance(r.get("devices"), list) else []
            if r.get("device") == profile_dev or profile_dev in r_devs:
                r_props = r.get("props") if isinstance(r.get("props"), dict) else {}
                if "mute" in r_props:
                    mute = bool(r_props.get("mute", False))
                ch_vols = r_props.get("channelVolumes")
                if isinstance(ch_vols, list) and ch_vols:
                    linear_vols = [float(v) for v in ch_vols if isinstance(v, (int, float))]
                break

    # 2. Check node's own Props
    for p in params.get("Props") or []:
        if not isinstance(p, dict):
            continue
        if mute is None and "mute" in p:
            mute = bool(p.get("mute", False))
        if not linear_vols:
            ch_vols = p.get("channelVolumes")
            if isinstance(ch_vols, list) and ch_vols:
                linear_vols = [float(v) for v in ch_vols if isinstance(v, (int, float))]
            elif isinstance(p.get("volume"), (int, float)):
                linear_vols = [float(p["volume"])]

    is_muted = bool(mute) if mute is not None else False
    if not linear_vols:
        return 1.0, 100, "0.00 dB", is_muted

    avg_linear = max(0.0, sum(linear_vols) / len(linear_vols))
    # PipeWire channelVolumes use a cubic scale relative to UI/wpctl volume: user_vol = cbrt(linear)
    cubic_ratio = avg_linear ** (1.0 / 3.0) if avg_linear > 0.0 else 0.0
    pct = max(0, min(150, int(round(cubic_ratio * 100.0))))
    ratio = round(pct / 100.0, 2)
    return ratio, pct, ratio_to_db(ratio), is_muted


def _map_pw_availability(val: Any) -> str:
    s = str(val or "unknown").lower()
    if s in ("no", "not available"):
        return "not available"
    if s in ("yes", "available"):
        return "available"
    return "unknown"


def _extract_pw_node_ports(
    node_obj: dict[str, Any],
    device_obj: dict[str, Any] | None,
    direction: str,
) -> tuple[str, list[dict[str, str]]]:
    """Return (active_port_name, ports_list) for a Sink ('Output') or Source ('Input') node."""
    if not isinstance(device_obj, dict):
        return "", []
    info = node_obj.get("info") if isinstance(node_obj.get("info"), dict) else {}
    props = info.get("props") if isinstance(info.get("props"), dict) else {}
    profile_dev = props.get("card.profile.device")

    dev_info = device_obj.get("info") if isinstance(device_obj.get("info"), dict) else {}
    dev_params = dev_info.get("params") if isinstance(dev_info.get("params"), dict) else {}

    active_port = ""
    for r in dev_params.get("Route") or []:
        if not isinstance(r, dict):
            continue
        if str(r.get("direction") or "").lower() != direction.lower():
            continue
        r_devs = r.get("devices") if isinstance(r.get("devices"), list) else []
        if profile_dev is None or r.get("device") == profile_dev or profile_dev in r_devs:
            active_port = str(r.get("name") or "")
            break

    ports: list[dict[str, str]] = []
    seen: set[str] = set()
    for er in dev_params.get("EnumRoute") or []:
        if not isinstance(er, dict):
            continue
        if str(er.get("direction") or "").lower() != direction.lower():
            continue
        er_devs = er.get("devices") if isinstance(er.get("devices"), list) else []
        if profile_dev is not None and er_devs and profile_dev not in er_devs:
            continue
        p_name = str(er.get("name") or "")
        if not p_name or p_name in seen:
            continue
        seen.add(p_name)
        ports.append(
            {
                "name": p_name,
                "description": str(er.get("description") or p_name),
                "available": _map_pw_availability(er.get("available")),
            }
        )

    return active_port, ports


def _count_profile_classes(classes_data: Any) -> tuple[int, int]:
    """Extract (sinks_count, sources_count) from a PipeWire EnumProfile `classes` structure."""
    sinks_cnt = 0
    sources_cnt = 0
    if not isinstance(classes_data, list):
        return 0, 0
    for entry in classes_data:
        if isinstance(entry, list) and len(entry) >= 2:
            cls_name = str(entry[0])
            cnt = entry[1] if isinstance(entry[1], int) else 0
            if cls_name == "Audio/Sink":
                sinks_cnt += cnt
            elif cls_name == "Audio/Source":
                sources_cnt += cnt
    return sinks_cnt, sources_cnt


def get_status_pw(pw_objects: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Collect full pavucontrol state natively via `pw-dump` (PipeWire / WirePlumber fallback)."""
    objects = pw_objects if pw_objects is not None else (run_pw_dump() or [])

    default_sink = ""
    default_source = ""
    configured_sink = ""
    configured_source = ""
    target_meta_by_subject: dict[int, Any] = {}

    devices_by_id: dict[int, dict[str, Any]] = {}
    nodes_by_id: dict[int, dict[str, Any]] = {}
    nodes_by_serial: dict[int, dict[str, Any]] = {}
    nodes_by_name: dict[str, dict[str, Any]] = {}
    links: list[dict[str, Any]] = []

    for obj in objects:
        if not isinstance(obj, dict):
            continue
        oid = int(obj.get("id", -1))
        otype = str(obj.get("type") or "")

        if otype == "PipeWire:Interface:Metadata":
            m_props = obj.get("props") if isinstance(obj.get("props"), dict) else {}
            if m_props.get("metadata.name") == "default":
                for m_item in obj.get("metadata") or []:
                    if not isinstance(m_item, dict):
                        continue
                    subj = int(m_item.get("subject", -1))
                    key = str(m_item.get("key") or "")
                    val = m_item.get("value")
                    val_name = val.get("name", "") if isinstance(val, dict) else str(val or "")
                    if subj == 0:
                        if key == "default.audio.sink" and val_name:
                            default_sink = str(val_name)
                        elif key == "default.audio.source" and val_name:
                            default_source = str(val_name)
                        elif key == "default.configured.audio.sink" and val_name:
                            configured_sink = str(val_name)
                        elif key == "default.configured.audio.source" and val_name:
                            configured_source = str(val_name)
                    elif key in ("target.node", "target.object") and val is not None:
                        target_meta_by_subject[subj] = val

        elif otype == "PipeWire:Interface:Device":
            devices_by_id[oid] = obj

        elif otype == "PipeWire:Interface:Node":
            nodes_by_id[oid] = obj
            info = obj.get("info") if isinstance(obj.get("info"), dict) else {}
            props = info.get("props") if isinstance(info.get("props"), dict) else {}
            serial = props.get("object.serial")
            if isinstance(serial, int):
                nodes_by_serial[serial] = obj
            n_name = str(props.get("node.name") or "")
            if n_name:
                nodes_by_name[n_name] = obj

        elif otype == "PipeWire:Interface:Link":
            links.append(obj)

    if not default_sink:
        default_sink = configured_sink
    if not default_source:
        default_source = configured_source

    sinks_by_index: dict[int, dict[str, Any]] = {}
    sinks: list[dict[str, Any]] = []
    sources_by_index: dict[int, dict[str, Any]] = {}
    sources: list[dict[str, Any]] = []

    for oid, obj in sorted(nodes_by_id.items()):
        info = obj.get("info") if isinstance(obj.get("info"), dict) else {}
        props = info.get("props") if isinstance(info.get("props"), dict) else {}
        media_class = str(props.get("media.class") or "")

        if media_class in ("Audio/Sink", "Audio/Duplex"):
            name = str(props.get("node.name") or f"sink_{oid}")
            desc = str(
                props.get("node.description")
                or props.get("device.description")
                or props.get("node.nick")
                or props.get("media.name")
                or name
            )
            dev_id = props.get("device.id")
            dev_obj = devices_by_id.get(int(dev_id)) if isinstance(dev_id, int) else None
            dev_props = (
                dev_obj.get("info", {}).get("props", {})
                if isinstance(dev_obj, dict) and isinstance(dev_obj.get("info"), dict)
                else {}
            )
            vol_ratio, vol_pct, db_str, is_muted = extract_pw_node_volume(obj, dev_obj)
            active_port, ports = _extract_pw_node_ports(obj, dev_obj, "Output")
            state = str(info.get("state") or "IDLE").upper()
            api = str(props.get("device.api") or dev_props.get("device.api") or "")
            sink_obj = {
                "index": oid,
                "name": name,
                "description": desc,
                "driver": "PipeWire",
                "api": api,
                "state": state,
                "mute": is_muted,
                "volume": vol_ratio,
                "volume_pct": vol_pct,
                "db": db_str,
                "is_default": (name == default_sink),
                "active_port": active_port,
                "ports": ports,
            }
            sinks.append(sink_obj)
            sinks_by_index[oid] = sink_obj

        elif media_class in ("Audio/Source", "Audio/Source/Virtual"):
            name = str(props.get("node.name") or f"source_{oid}")
            desc = str(
                props.get("node.description")
                or props.get("device.description")
                or props.get("node.nick")
                or props.get("media.name")
                or name
            )
            dev_id = props.get("device.id")
            dev_obj = devices_by_id.get(int(dev_id)) if isinstance(dev_id, int) else None
            dev_props = (
                dev_obj.get("info", {}).get("props", {})
                if isinstance(dev_obj, dict) and isinstance(dev_obj.get("info"), dict)
                else {}
            )
            vol_ratio, vol_pct, db_str, is_muted = extract_pw_node_volume(obj, dev_obj)
            active_port, ports = _extract_pw_node_ports(obj, dev_obj, "Input")
            state = str(info.get("state") or "IDLE").upper()
            api = str(props.get("device.api") or dev_props.get("device.api") or "")
            is_monitor = (
                name.endswith(".monitor")
                or str(props.get("device.class") or "").lower() == "monitor"
                or bool(props.get("stream.monitor"))
            )
            src_obj = {
                "index": oid,
                "name": name,
                "description": desc,
                "driver": "PipeWire",
                "api": api,
                "state": state,
                "mute": is_muted,
                "volume": vol_ratio,
                "volume_pct": vol_pct,
                "db": db_str,
                "is_default": (name == default_source),
                "is_monitor": is_monitor,
                "active_port": active_port,
                "ports": ports,
            }
            sources.append(src_obj)
            sources_by_index[oid] = src_obj

    # If default_sink / default_source wasn't in metadata, mark the first sink/source as default
    if sinks and not any(s["is_default"] for s in sinks):
        sinks[0]["is_default"] = True
        default_sink = sinks[0]["name"]
    if sources and not any(s["is_default"] for s in sources):
        for s in sources:
            if not s["is_monitor"]:
                s["is_default"] = True
                default_source = s["name"]
                break

    # Build active Link maps: output_node_id -> input_node_id and input_node_id -> output_node_id
    out_to_in_links: dict[int, int] = {}
    in_to_out_links: dict[int, int] = {}
    for lnk in links:
        l_info = lnk.get("info") if isinstance(lnk.get("info"), dict) else {}
        out_id = l_info.get("output-node-id")
        in_id = l_info.get("input-node-id")
        if isinstance(out_id, int) and isinstance(in_id, int):
            if in_id in sinks_by_index:
                out_to_in_links[out_id] = in_id
            if out_id in sources_by_index or out_id in sinks_by_index:
                in_to_out_links[in_id] = out_id

    default_sink_obj = next((s for s in sinks if s["is_default"]), sinks[0] if sinks else {})
    default_source_obj = next((s for s in sources if s["is_default"]), sources[0] if sources else {})

    sink_inputs: list[dict[str, Any]] = []
    source_outputs: list[dict[str, Any]] = []

    for oid, obj in sorted(nodes_by_id.items()):
        info = obj.get("info") if isinstance(obj.get("info"), dict) else {}
        props = info.get("props") if isinstance(info.get("props"), dict) else {}
        media_class = str(props.get("media.class") or "")

        if media_class == "Stream/Output/Audio":
            app_name = str(
                props.get("application.name") or props.get("node.name") or props.get("media.name") or "Playback Stream"
            )
            media_name = str(props.get("media.name") or "")
            vol_ratio, vol_pct, db_str, is_muted = extract_pw_node_volume(obj)

            # Resolve target sink via Link -> metadata target -> target.object -> node.driver-id -> default
            sink_idx = out_to_in_links.get(oid, -1)
            if sink_idx not in sinks_by_index and oid in target_meta_by_subject:
                t_val = target_meta_by_subject[oid]
                if isinstance(t_val, int):
                    if t_val in sinks_by_index:
                        sink_idx = t_val
                    elif t_val in nodes_by_serial and nodes_by_serial[t_val]["id"] in sinks_by_index:
                        sink_idx = int(nodes_by_serial[t_val]["id"])
                elif isinstance(t_val, str) and t_val in nodes_by_name:
                    cand_id = int(nodes_by_name[t_val]["id"])
                    if cand_id in sinks_by_index:
                        sink_idx = cand_id
            if sink_idx not in sinks_by_index:
                drv_id = props.get("node.driver-id")
                if isinstance(drv_id, int) and drv_id in sinks_by_index:
                    sink_idx = drv_id
            target_sink = sinks_by_index.get(sink_idx, default_sink_obj)
            resolved_sink_idx = int(target_sink.get("index", sink_idx))

            sink_inputs.append(
                {
                    "index": oid,
                    "app_name": app_name,
                    "media_name": media_name,
                    "sink": resolved_sink_idx,
                    "sink_name": str(target_sink.get("name") or ""),
                    "sink_description": str(target_sink.get("description") or "Default Output"),
                    "driver": "PipeWire",
                    "corked": str(info.get("state") or "").lower() != "running",
                    "mute": is_muted,
                    "volume": vol_ratio,
                    "volume_pct": vol_pct,
                    "db": db_str,
                }
            )

        elif media_class == "Stream/Input/Audio":
            app_name = str(
                props.get("application.name") or props.get("node.name") or props.get("media.name") or "Recording Stream"
            )
            media_name = str(props.get("media.name") or "")
            node_name = str(props.get("node.name") or "")
            is_virtual = (
                app_name.strip().lower() in VIRTUAL_RECORDER_NAMES
                or node_name.strip().lower() in VIRTUAL_RECORDER_NAMES
                or media_name.strip().lower() == "peak detect"
                or bool(props.get("stream.monitor"))
                or bool(props.get("stream.capture.sink"))
            )
            vol_ratio, vol_pct, db_str, is_muted = extract_pw_node_volume(obj)

            src_idx = in_to_out_links.get(oid, -1)
            if src_idx not in sources_by_index and src_idx not in sinks_by_index:
                drv_id = props.get("node.driver-id")
                if isinstance(drv_id, int) and (drv_id in sources_by_index or drv_id in sinks_by_index):
                    src_idx = drv_id
            if src_idx in sources_by_index:
                target_src = sources_by_index[src_idx]
            elif src_idx in sinks_by_index:
                mon_sink = sinks_by_index[src_idx]
                target_src = {
                    "index": mon_sink["index"],
                    "name": f"{mon_sink['name']}.monitor",
                    "description": f"Monitor of {mon_sink['description']}",
                }
            else:
                target_src = default_source_obj
            resolved_src_idx = int(target_src.get("index", src_idx))

            source_outputs.append(
                {
                    "index": oid,
                    "app_name": app_name,
                    "media_name": media_name,
                    "source": resolved_src_idx,
                    "source_name": str(target_src.get("name") or ""),
                    "source_description": str(target_src.get("description") or "Default Input"),
                    "driver": "PipeWire",
                    "corked": str(info.get("state") or "").lower() != "running",
                    "mute": is_muted,
                    "volume": vol_ratio,
                    "volume_pct": vol_pct,
                    "db": db_str,
                    "is_virtual": is_virtual,
                }
            )

    cards: list[dict[str, Any]] = []
    for oid, dev in sorted(devices_by_id.items()):
        info = dev.get("info") if isinstance(dev.get("info"), dict) else {}
        props = info.get("props") if isinstance(info.get("props"), dict) else {}
        if str(props.get("media.class") or "") != "Audio/Device":
            continue
        params = info.get("params") if isinstance(info.get("params"), dict) else {}
        name = str(props.get("device.name") or f"card_{oid}")
        desc = str(
            props.get("device.description")
            or props.get("device.nick")
            or props.get("device.product.name")
            or props.get("api.alsa.card.name")
            or name
        )
        product_name = str(props.get("device.product.name") or props.get("api.alsa.card.longname") or "")
        api = str(props.get("device.api") or "")
        driver = str(props.get("alsa.driver_name") or api or "PipeWire")

        active_prof = ""
        active_prof_desc = ""
        for p in params.get("Profile") or []:
            if isinstance(p, dict) and p.get("name"):
                active_prof = str(p.get("name"))
                active_prof_desc = str(p.get("description") or active_prof)
                break

        profiles: list[dict[str, Any]] = []
        for ep in params.get("EnumProfile") or []:
            if not isinstance(ep, dict) or not ep.get("name"):
                continue
            p_name = str(ep.get("name"))
            p_desc = str(ep.get("description") or p_name)
            if p_name == active_prof and not active_prof_desc:
                active_prof_desc = p_desc
            sinks_cnt, sources_cnt = _count_profile_classes(ep.get("classes"))
            avail_raw = str(ep.get("available") or "yes").lower()
            profiles.append(
                {
                    "name": p_name,
                    "description": p_desc,
                    "sinks": sinks_cnt,
                    "sources": sources_cnt,
                    "priority": int(ep.get("priority", 0)),
                    "available": avail_raw != "no",
                }
            )
        profiles.sort(key=lambda item: (item["name"] == "off", -item["priority"]))

        cards.append(
            {
                "index": oid,
                "name": name,
                "description": desc,
                "product_name": product_name,
                "driver": driver,
                "api": api,
                "bus": str(props.get("device.bus") or ""),
                "form_factor": str(props.get("device.form-factor") or props.get("device.form_factor") or ""),
                "active_profile": active_prof,
                "active_profile_description": active_prof_desc or active_prof,
                "profiles": profiles,
            }
        )

    return {
        "default_sink": default_sink,
        "default_source": default_source,
        "sinks": sinks,
        "sources": sources,
        "sink_inputs": sink_inputs,
        "source_outputs": source_outputs,
        "cards": cards,
    }


def _resolve_pw_node(
    identifier: str,
    media_classes: tuple[str, ...],
    pw_objects: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Resolve a PipeWire Node object by numeric ID, node.name, or @DEFAULT_AUDIO_*@ token."""
    objects = pw_objects if pw_objects is not None else (run_pw_dump() or [])
    ident = str(identifier).strip()

    # Check if identifier is numeric ID
    if ident.isdigit():
        target_id = int(ident)
        for obj in objects:
            if isinstance(obj, dict) and obj.get("id") == target_id:
                return obj

    # Match by node.name across matching media.class nodes
    for obj in objects:
        if not isinstance(obj, dict) or obj.get("type") != "PipeWire:Interface:Node":
            continue
        info = obj.get("info") if isinstance(obj.get("info"), dict) else {}
        props = info.get("props") if isinstance(info.get("props"), dict) else {}
        mc = str(props.get("media.class") or "")
        if media_classes and mc not in media_classes:
            continue
        if str(props.get("node.name") or "") == ident:
            return obj

    return None


def _resolve_pw_device(
    identifier: str,
    pw_objects: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Resolve a PipeWire Audio/Device card object by numeric ID or device.name."""
    objects = pw_objects if pw_objects is not None else (run_pw_dump() or [])
    ident = str(identifier).strip()

    if ident.isdigit():
        target_id = int(ident)
        for obj in objects:
            if isinstance(obj, dict) and obj.get("id") == target_id:
                return obj

    for obj in objects:
        if not isinstance(obj, dict) or obj.get("type") != "PipeWire:Interface:Device":
            continue
        info = obj.get("info") if isinstance(obj.get("info"), dict) else {}
        props = info.get("props") if isinstance(info.get("props"), dict) else {}
        if str(props.get("device.name") or "") == ident:
            return obj

    return None


def run_pw_mutation(cmd: str, args: list[str], pw_objects: list[dict[str, Any]] | None = None) -> bool:
    """Execute a pavucontrol mutation using `wpctl`, `pw-cli`, or `pw-metadata`."""
    objects = pw_objects if pw_objects is not None else (run_pw_dump() or [])

    if cmd in ("set-sink-volume", "set-source-volume", "set-sink-input-volume", "set-source-output-volume"):
        target = args[0]
        pct = clamp_pct(args[1])
        ratio_str = f"{pct / 100.0:.2f}"
        if target in ("@DEFAULT_AUDIO_SINK@", "@DEFAULT_AUDIO_SOURCE@"):
            return run_cli_cmd(["wpctl", "set-volume", target, ratio_str])
        mc = (
            ("Audio/Sink", "Audio/Duplex")
            if "sink" in cmd and "input" not in cmd
            else ("Audio/Source", "Audio/Source/Virtual")
            if "source" in cmd and "output" not in cmd
            else ("Stream/Output/Audio", "Stream/Input/Audio")
        )
        node = _resolve_pw_node(target, mc, objects)
        if not node:
            return False
        return run_cli_cmd(["wpctl", "set-volume", str(node["id"]), ratio_str])

    if cmd in ("set-sink-mute", "set-source-mute", "set-sink-input-mute", "set-source-output-mute"):
        target = args[0]
        mute_arg = args[1]
        if target in ("@DEFAULT_AUDIO_SINK@", "@DEFAULT_AUDIO_SOURCE@"):
            return run_cli_cmd(["wpctl", "set-mute", target, mute_arg])
        mc = (
            ("Audio/Sink", "Audio/Duplex")
            if "sink" in cmd and "input" not in cmd
            else ("Audio/Source", "Audio/Source/Virtual")
            if "source" in cmd and "output" not in cmd
            else ("Stream/Output/Audio", "Stream/Input/Audio")
        )
        node = _resolve_pw_node(target, mc, objects)
        if not node:
            return False
        return run_cli_cmd(["wpctl", "set-mute", str(node["id"]), mute_arg])

    if cmd in ("set-default-sink", "set-default-source"):
        target = args[0]
        mc = ("Audio/Sink", "Audio/Duplex") if cmd == "set-default-sink" else ("Audio/Source", "Audio/Source/Virtual")
        node = _resolve_pw_node(target, mc, objects)
        if not node:
            return False
        return run_cli_cmd(["wpctl", "set-default", str(node["id"])])

    if cmd in ("set-sink-port", "set-source-port"):
        target, port_name = args[0], args[1]
        mc = ("Audio/Sink", "Audio/Duplex") if cmd == "set-sink-port" else ("Audio/Source", "Audio/Source/Virtual")
        node = _resolve_pw_node(target, mc, objects)
        if not node:
            return False
        info = node.get("info") if isinstance(node.get("info"), dict) else {}
        props = info.get("props") if isinstance(info.get("props"), dict) else {}
        dev_id = props.get("device.id")
        profile_dev = props.get("card.profile.device")
        if not isinstance(dev_id, int):
            return False
        dev_obj = next((o for o in objects if isinstance(o, dict) and o.get("id") == dev_id), None)
        if not dev_obj:
            return False
        dev_params = dev_obj.get("info", {}).get("params", {})
        route_idx: int | None = None
        for er in dev_params.get("EnumRoute") or []:
            if isinstance(er, dict) and str(er.get("name") or "") == port_name:
                route_idx = int(er.get("index", -1))
                break
        if route_idx is None or route_idx < 0:
            return False
        if profile_dev is not None and shutil.which("pw-cli"):
            payload = json.dumps({"index": route_idx, "device": int(profile_dev), "save": True})
            if run_cli_cmd(["pw-cli", "set-param", str(dev_id), "Route", payload]):
                return True
        return run_cli_cmd(["wpctl", "set-route", str(dev_id), str(route_idx)])

    if cmd == "set-card-profile":
        card_target, profile_name = args[0], args[1]
        dev_obj = _resolve_pw_device(card_target, objects)
        if not dev_obj:
            return False
        dev_id = int(dev_obj["id"])
        dev_params = dev_obj.get("info", {}).get("params", {})
        prof_idx: int | None = None
        for ep in dev_params.get("EnumProfile") or []:
            if isinstance(ep, dict) and str(ep.get("name") or "") == profile_name:
                prof_idx = int(ep.get("index", -1))
                break
        if prof_idx is None or prof_idx < 0:
            return False
        return run_cli_cmd(["wpctl", "set-profile", str(dev_id), str(prof_idx)])

    if cmd in ("move-sink-input", "move-source-output"):
        stream_ident, target_ident = args[0], args[1]
        stream_mc = ("Stream/Output/Audio",) if cmd == "move-sink-input" else ("Stream/Input/Audio",)
        target_mc = (
            ("Audio/Sink", "Audio/Duplex")
            if cmd == "move-sink-input"
            else ("Audio/Source", "Audio/Source/Virtual")
        )
        stream_node = _resolve_pw_node(stream_ident, stream_mc, objects)
        target_node = _resolve_pw_node(target_ident, target_mc, objects)
        if not stream_node or not target_node:
            return False
        stream_id = str(stream_node["id"])
        t_props = target_node.get("info", {}).get("props", {})
        target_serial = t_props.get("object.serial")
        target_id = int(target_node["id"])
        ok = False
        if isinstance(target_serial, int):
            ok = run_cli_cmd(["pw-metadata", "-n", "default", stream_id, "target.object", str(target_serial), "Spa:Id"])
        if run_cli_cmd(["pw-metadata", "-n", "default", stream_id, "target.node", str(target_id), "Spa:Id"]):
            ok = True
        return ok

    return False


def get_status() -> dict[str, Any]:
    """Collect full pavucontrol state across info, sinks, sources, streams, and cards.

    Uses `pactl -f json` when `pactl` is available, and falls back to native
    PipeWire / WirePlumber (`pw-dump`) when `pactl` is not installed.
    """
    info = run_pactl_json(["info"])
    if info is None:
        return get_status_pw()

    default_sink = str(info.get("default_sink_name") or "")
    default_source = str(info.get("default_source_name") or "")

    raw_sinks = run_pactl_json(["list", "sinks"]) or []
    raw_sources = run_pactl_json(["list", "sources"]) or []
    raw_sink_inputs = run_pactl_json(["list", "sink-inputs"]) or []
    raw_source_outputs = run_pactl_json(["list", "source-outputs"]) or []
    raw_cards = run_pactl_json(["list", "cards"]) or []

    sinks_by_index: dict[int, dict[str, Any]] = {}
    sinks: list[dict[str, Any]] = []
    for s in raw_sinks:
        if not isinstance(s, dict):
            continue
        idx = int(s.get("index", -1))
        name = str(s.get("name") or "")
        props = s.get("properties") if isinstance(s.get("properties"), dict) else {}
        desc = str(s.get("description") or props.get("device.description") or props.get("node.nick") or name)
        vol_ratio, vol_pct, db_str = extract_volume(s.get("volume"))
        ports = []
        for p in s.get("ports") or []:
            if isinstance(p, dict) and p.get("name"):
                ports.append(
                    {
                        "name": str(p.get("name")),
                        "description": str(p.get("description") or p.get("name")),
                        "available": str(p.get("availability") or "unknown"),
                    }
                )
        sink_obj = {
            "index": idx,
            "name": name,
            "description": desc,
            "driver": str(s.get("driver") or "PipeWire"),
            "api": str(props.get("device.api") or ""),
            "state": str(s.get("state") or "IDLE"),
            "mute": bool(s.get("mute", False)),
            "volume": vol_ratio,
            "volume_pct": vol_pct,
            "db": db_str,
            "is_default": (name == default_sink),
            "active_port": str(s.get("active_port") or ""),
            "ports": ports,
        }
        sinks.append(sink_obj)
        sinks_by_index[idx] = sink_obj

    sources_by_index: dict[int, dict[str, Any]] = {}
    sources: list[dict[str, Any]] = []
    for src in raw_sources:
        if not isinstance(src, dict):
            continue
        idx = int(src.get("index", -1))
        name = str(src.get("name") or "")
        props = src.get("properties") if isinstance(src.get("properties"), dict) else {}
        desc = str(src.get("description") or props.get("device.description") or props.get("node.nick") or name)
        vol_ratio, vol_pct, db_str = extract_volume(src.get("volume"))
        is_monitor = (
            bool(src.get("monitor_source"))
            or name.endswith(".monitor")
            or str(props.get("device.class") or "").lower() == "monitor"
        )
        ports = []
        for p in src.get("ports") or []:
            if isinstance(p, dict) and p.get("name"):
                ports.append(
                    {
                        "name": str(p.get("name")),
                        "description": str(p.get("description") or p.get("name")),
                        "available": str(p.get("availability") or "unknown"),
                    }
                )
        src_obj = {
            "index": idx,
            "name": name,
            "description": desc,
            "driver": str(src.get("driver") or "PipeWire"),
            "api": str(props.get("device.api") or ""),
            "state": str(src.get("state") or "IDLE"),
            "mute": bool(src.get("mute", False)),
            "volume": vol_ratio,
            "volume_pct": vol_pct,
            "db": db_str,
            "is_default": (name == default_source),
            "is_monitor": is_monitor,
            "active_port": str(src.get("active_port") or ""),
            "ports": ports,
        }
        sources.append(src_obj)
        sources_by_index[idx] = src_obj

    sink_inputs: list[dict[str, Any]] = []
    for si in raw_sink_inputs:
        if not isinstance(si, dict):
            continue
        idx = int(si.get("index", -1))
        sink_idx = int(si.get("sink", -1))
        props = si.get("properties") if isinstance(si.get("properties"), dict) else {}
        app_name = str(
            props.get("application.name") or props.get("node.name") or props.get("media.name") or "Playback Stream"
        )
        media_name = str(props.get("media.name") or "")
        vol_ratio, vol_pct, db_str = extract_volume(si.get("volume"))
        target_sink = sinks_by_index.get(sink_idx, {})
        sink_inputs.append(
            {
                "index": idx,
                "app_name": app_name,
                "media_name": media_name,
                "sink": sink_idx,
                "sink_name": str(target_sink.get("name") or ""),
                "sink_description": str(target_sink.get("description") or "Default Output"),
                "driver": str(si.get("driver") or "PipeWire"),
                "corked": bool(si.get("corked", False)),
                "mute": bool(si.get("mute", False)),
                "volume": vol_ratio,
                "volume_pct": vol_pct,
                "db": db_str,
            }
        )

    source_outputs: list[dict[str, Any]] = []
    for so in raw_source_outputs:
        if not isinstance(so, dict):
            continue
        idx = int(so.get("index", -1))
        src_idx = int(so.get("source", -1))
        props = so.get("properties") if isinstance(so.get("properties"), dict) else {}
        app_name = str(
            props.get("application.name") or props.get("node.name") or props.get("media.name") or "Recording Stream"
        )
        media_name = str(props.get("media.name") or "")
        node_name = str(props.get("node.name") or "")
        is_virtual = (
            app_name.strip().lower() in VIRTUAL_RECORDER_NAMES
            or node_name.strip().lower() in VIRTUAL_RECORDER_NAMES
            or media_name.strip().lower() == "peak detect"
        )
        vol_ratio, vol_pct, db_str = extract_volume(so.get("volume"))
        target_src = sources_by_index.get(src_idx, {})
        source_outputs.append(
            {
                "index": idx,
                "app_name": app_name,
                "media_name": media_name,
                "source": src_idx,
                "source_name": str(target_src.get("name") or ""),
                "source_description": str(target_src.get("description") or "Default Input"),
                "driver": str(so.get("driver") or "PipeWire"),
                "corked": bool(so.get("corked", False)),
                "mute": bool(so.get("mute", False)),
                "volume": vol_ratio,
                "volume_pct": vol_pct,
                "db": db_str,
                "is_virtual": is_virtual,
            }
        )

    cards: list[dict[str, Any]] = []
    for c in raw_cards:
        if not isinstance(c, dict):
            continue
        idx = int(c.get("index", -1))
        name = str(c.get("name") or "")
        props = c.get("properties") if isinstance(c.get("properties"), dict) else {}
        desc = str(
            props.get("device.description")
            or props.get("device.nick")
            or props.get("device.product.name")
            or props.get("api.alsa.card.name")
            or name
        )
        product_name = str(props.get("device.product.name") or props.get("api.alsa.card.longname") or "")
        active_prof = str(c.get("active_profile") or "")
        raw_profiles = c.get("profiles") or {}
        profiles: list[dict[str, Any]] = []
        active_prof_desc = active_prof
        if isinstance(raw_profiles, dict):
            for prof_name, prof_data in raw_profiles.items():
                if not isinstance(prof_data, dict):
                    continue
                p_desc = str(prof_data.get("description") or prof_name)
                if prof_name == active_prof:
                    active_prof_desc = p_desc
                profiles.append(
                    {
                        "name": str(prof_name),
                        "description": p_desc,
                        "sinks": int(prof_data.get("sinks", 0)),
                        "sources": int(prof_data.get("sources", 0)),
                        "priority": int(prof_data.get("priority", 0)),
                        "available": bool(prof_data.get("available", True)),
                    }
                )
        profiles.sort(key=lambda item: (item["name"] == "off", -item["priority"]))
        cards.append(
            {
                "index": idx,
                "name": name,
                "description": desc,
                "product_name": product_name,
                "driver": str(c.get("driver") or ""),
                "api": str(props.get("device.api") or ""),
                "bus": str(props.get("device.bus") or ""),
                "form_factor": str(props.get("device.form_factor") or ""),
                "active_profile": active_prof,
                "active_profile_description": active_prof_desc,
                "profiles": profiles,
            }
        )

    return {
        "default_sink": default_sink,
        "default_source": default_source,
        "sinks": sinks,
        "sources": sources,
        "sink_inputs": sink_inputs,
        "source_outputs": source_outputs,
        "cards": cards,
    }


def clamp_pct(val_str: str) -> int:
    """Parse and clamp a volume percentage string to 0..150."""
    try:
        pct = int(round(float(val_str.strip().rstrip("%"))))
    except ValueError:
        pct = 100
    return max(0, min(150, pct))


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    cmd = args[0] if args else "status"

    if cmd == "status":
        print(json.dumps(get_status()))
        return 0

    if cmd == "set-sink-volume" and len(args) >= 3:
        pct = clamp_pct(args[2])
        ok = run_pactl_cmd(["set-sink-volume", args[1], f"{pct}%"]) or run_pw_mutation(cmd, args[1:])
        return 0 if ok else 1

    if cmd == "set-sink-mute" and len(args) >= 3:
        ok = run_pactl_cmd(["set-sink-mute", args[1], args[2]]) or run_pw_mutation(cmd, args[1:])
        return 0 if ok else 1

    if cmd == "set-default-sink" and len(args) >= 2:
        ok = run_pactl_cmd(["set-default-sink", args[1]]) or run_pw_mutation(cmd, args[1:])
        return 0 if ok else 1

    if cmd == "set-sink-port" and len(args) >= 3:
        ok = run_pactl_cmd(["set-sink-port", args[1], args[2]]) or run_pw_mutation(cmd, args[1:])
        return 0 if ok else 1

    if cmd == "set-source-volume" and len(args) >= 3:
        pct = clamp_pct(args[2])
        ok = run_pactl_cmd(["set-source-volume", args[1], f"{pct}%"]) or run_pw_mutation(cmd, args[1:])
        return 0 if ok else 1

    if cmd == "set-source-mute" and len(args) >= 3:
        ok = run_pactl_cmd(["set-source-mute", args[1], args[2]]) or run_pw_mutation(cmd, args[1:])
        return 0 if ok else 1

    if cmd == "set-default-source" and len(args) >= 2:
        ok = run_pactl_cmd(["set-default-source", args[1]]) or run_pw_mutation(cmd, args[1:])
        return 0 if ok else 1

    if cmd == "set-source-port" and len(args) >= 3:
        ok = run_pactl_cmd(["set-source-port", args[1], args[2]]) or run_pw_mutation(cmd, args[1:])
        return 0 if ok else 1

    if cmd == "set-sink-input-volume" and len(args) >= 3:
        pct = clamp_pct(args[2])
        ok = run_pactl_cmd(["set-sink-input-volume", args[1], f"{pct}%"]) or run_pw_mutation(cmd, args[1:])
        return 0 if ok else 1

    if cmd == "set-sink-input-mute" and len(args) >= 3:
        ok = run_pactl_cmd(["set-sink-input-mute", args[1], args[2]]) or run_pw_mutation(cmd, args[1:])
        return 0 if ok else 1

    if cmd == "move-sink-input" and len(args) >= 3:
        ok = run_pactl_cmd(["move-sink-input", args[1], args[2]]) or run_pw_mutation(cmd, args[1:])
        return 0 if ok else 1

    if cmd == "set-source-output-volume" and len(args) >= 3:
        pct = clamp_pct(args[2])
        ok = run_pactl_cmd(["set-source-output-volume", args[1], f"{pct}%"]) or run_pw_mutation(cmd, args[1:])
        return 0 if ok else 1

    if cmd == "set-source-output-mute" and len(args) >= 3:
        ok = run_pactl_cmd(["set-source-output-mute", args[1], args[2]]) or run_pw_mutation(cmd, args[1:])
        return 0 if ok else 1

    if cmd == "move-source-output" and len(args) >= 3:
        ok = run_pactl_cmd(["move-source-output", args[1], args[2]]) or run_pw_mutation(cmd, args[1:])
        return 0 if ok else 1

    if cmd == "set-card-profile" and len(args) >= 3:
        ok = run_pactl_cmd(["set-card-profile", args[1], args[2]]) or run_pw_mutation(cmd, args[1:])
        return 0 if ok else 1

    print(json.dumps({"error": f"Unknown or incomplete command: {cmd}"}))
    return 1


if __name__ == "__main__":
    sys.exit(main())
