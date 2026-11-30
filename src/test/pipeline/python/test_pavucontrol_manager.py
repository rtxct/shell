"""
Unit and mocked-PATH CLI tests for scripts/audio/pavucontrol-manager.py.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[4]
PAVU_SCRIPT = REPO_ROOT / "src" / "app" / "scripts" / "audio" / "pavucontrol-manager.py"

spec = importlib.util.spec_from_file_location("pavucontrol_manager", PAVU_SCRIPT)
pavu_mod = importlib.util.module_from_spec(spec)
assert spec and spec.loader
spec.loader.exec_module(pavu_mod)


def test_extract_volume_and_clamp():
    ratio, pct, db = pavu_mod.extract_volume(
        {
            "front-left": {"value_percent": "80%", "db": "-5.81 dB"},
            "front-right": {"value_percent": "80%", "db": "-5.81 dB"},
        }
    )
    assert ratio == 0.80
    assert pct == 80
    assert db == "-5.81 dB"
    assert pavu_mod.clamp_pct("165%") == 150
    assert pavu_mod.clamp_pct("-10") == 0


def test_get_status_with_mocked_pactl():
    def fake_pactl_json(args):
        if args == ["info"]:
            return {
                "default_sink_name": "sink_bt",
                "default_source_name": "src_mic",
            }
        if args == ["list", "sinks"]:
            return [
                {
                    "index": 10,
                    "name": "sink_bt",
                    "description": "BT Headphones",
                    "driver": "PipeWire",
                    "state": "RUNNING",
                    "mute": False,
                    "volume": {"front-left": {"value_percent": "75%", "db": "-7.5 dB"}},
                    "active_port": "headset-output",
                    "ports": [
                        {
                            "name": "headset-output",
                            "description": "Headphones",
                            "availability": "available",
                        }
                    ],
                    "properties": {"device.api": "bluez5"},
                }
            ]
        if args == ["list", "sources"]:
            return [
                {
                    "index": 20,
                    "name": "src_mic",
                    "description": "Internal Mic",
                    "driver": "PipeWire",
                    "state": "IDLE",
                    "mute": False,
                    "volume": {"front-left": {"value_percent": "90%", "db": "-2.0 dB"}},
                    "active_port": "mic-in",
                    "ports": [],
                    "properties": {"device.api": "alsa"},
                }
            ]
        if args == ["list", "sink-inputs"]:
            return [
                {
                    "index": 100,
                    "sink": 10,
                    "driver": "PipeWire",
                    "corked": False,
                    "mute": False,
                    "volume": {"front-left": {"value_percent": "100%", "db": "0.00 dB"}},
                    "properties": {
                        "application.name": "Spotify",
                        "media.name": "Song",
                    },
                }
            ]
        if args == ["list", "source-outputs"]:
            return [
                {
                    "index": 200,
                    "source": 20,
                    "driver": "PipeWire",
                    "corked": False,
                    "mute": False,
                    "volume": {"front-left": {"value_percent": "100%", "db": "0.00 dB"}},
                    "properties": {
                        "application.name": "Quickshell Peak Detect",
                        "media.name": "Peak detect",
                    },
                }
            ]
        if args == ["list", "cards"]:
            return [
                {
                    "index": 44,
                    "name": "alsa_card.0",
                    "driver": "alsa",
                    "active_profile": "duplex",
                    "properties": {"device.description": "Built-in Audio"},
                    "profiles": {
                        "duplex": {
                            "description": "Analog Stereo Duplex",
                            "sinks": 1,
                            "sources": 1,
                            "priority": 100,
                            "available": True,
                        },
                        "off": {
                            "description": "Off",
                            "sinks": 0,
                            "sources": 0,
                            "priority": 0,
                            "available": True,
                        },
                    },
                }
            ]
        return []

    with patch.object(pavu_mod, "run_pactl_json", side_effect=fake_pactl_json):
        st = pavu_mod.get_status()
        assert st["default_sink"] == "sink_bt"
        assert len(st["sinks"]) == 1
        assert st["sinks"][0]["is_default"] is True
        assert st["sinks"][0]["volume_pct"] == 75
        assert len(st["sink_inputs"]) == 1
        assert st["sink_inputs"][0]["sink_description"] == "BT Headphones"
        assert len(st["source_outputs"]) == 1
        assert st["source_outputs"][0]["is_virtual"] is True
        assert len(st["cards"]) == 1
        assert st["cards"][0]["active_profile_description"] == "Analog Stereo Duplex"


def test_get_status_pw_fallback_when_no_pactl():
    fake_pw_objects = [
        {
            "id": 39,
            "type": "PipeWire:Interface:Metadata",
            "props": {"metadata.name": "default"},
            "metadata": [
                {"subject": 0, "key": "default.audio.sink", "value": {"name": "bluez_output.1"}},
                {"subject": 0, "key": "default.audio.source", "value": {"name": "alsa_input.0"}},
            ],
        },
        {
            "id": 44,
            "type": "PipeWire:Interface:Device",
            "info": {
                "props": {
                    "media.class": "Audio/Device",
                    "device.name": "alsa_card.0",
                    "device.description": "Built-in Audio",
                    "device.api": "alsa",
                    "alsa.driver_name": "snd_hda_intel",
                },
                "params": {
                    "Profile": [{"index": 1, "name": "duplex", "description": "Analog Stereo Duplex"}],
                    "EnumProfile": [
                        {
                            "index": 0,
                            "name": "off",
                            "description": "Off",
                            "priority": 0,
                            "available": "yes",
                            "classes": [0],
                        },
                        {
                            "index": 1,
                            "name": "duplex",
                            "description": "Analog Stereo Duplex",
                            "priority": 6565,
                            "available": "yes",
                            "classes": [2, ["Audio/Source", 1], ["Audio/Sink", 1]],
                        },
                    ],
                    "Route": [
                        {
                            "index": 2,
                            "direction": "Output",
                            "name": "analog-output-speaker",
                            "description": "Speakers",
                            "device": 7,
                            "devices": [7],
                            "props": {"mute": False, "channelVolumes": [0.064, 0.064]},
                        }
                    ],
                    "EnumRoute": [
                        {
                            "index": 2,
                            "direction": "Output",
                            "name": "analog-output-speaker",
                            "description": "Speakers",
                            "available": "unknown",
                            "devices": [7],
                        },
                        {
                            "index": 3,
                            "direction": "Output",
                            "name": "analog-output-headphones",
                            "description": "Headphones",
                            "available": "no",
                            "devices": [7],
                        },
                    ],
                },
            },
        },
        {
            "id": 43,
            "type": "PipeWire:Interface:Node",
            "info": {
                "state": "suspended",
                "props": {
                    "media.class": "Audio/Sink",
                    "node.name": "alsa_output.0",
                    "node.description": "Built-in Audio Analog Stereo",
                    "device.id": 44,
                    "card.profile.device": 7,
                    "device.api": "alsa",
                },
                "params": {"Props": [{"mute": False, "channelVolumes": [0.064, 0.064]}]},
            },
        },
        {
            "id": 90,
            "type": "PipeWire:Interface:Node",
            "info": {
                "state": "running",
                "props": {
                    "media.class": "Audio/Sink",
                    "node.name": "bluez_output.1",
                    "node.description": "soundcore Liberty 4 NC",
                    "device.api": "bluez5",
                    "object.serial": 6031,
                },
                "params": {"Props": [{"mute": False, "channelVolumes": [0.064, 0.064]}]},
            },
        },
        {
            "id": 51,
            "type": "PipeWire:Interface:Node",
            "info": {
                "state": "suspended",
                "props": {
                    "media.class": "Audio/Source",
                    "node.name": "alsa_input.0",
                    "node.description": "Built-in Mic",
                    "device.id": 44,
                },
                "params": {"Props": [{"mute": False, "channelVolumes": [1.0, 1.0]}]},
            },
        },
        {
            "id": 105,
            "type": "PipeWire:Interface:Node",
            "info": {
                "state": "running",
                "props": {
                    "media.class": "Stream/Output/Audio",
                    "application.name": "Zen",
                    "media.name": "YouTube",
                    "node.driver-id": 90,
                },
                "params": {"Props": [{"mute": False, "channelVolumes": [1.0, 1.0]}]},
            },
        },
        {
            "id": 62,
            "type": "PipeWire:Interface:Link",
            "info": {"output-node-id": 105, "input-node-id": 90},
        },
    ]

    with (
        patch.object(pavu_mod, "run_pactl_json", return_value=None),
        patch.object(pavu_mod, "run_pw_dump", return_value=fake_pw_objects),
    ):
        st = pavu_mod.get_status()
        assert st["default_sink"] == "bluez_output.1"
        assert len(st["sinks"]) == 2
        by_name = {s["name"]: s for s in st["sinks"]}
        assert by_name["alsa_output.0"]["volume_pct"] == 40
        assert by_name["alsa_output.0"]["active_port"] == "analog-output-speaker"
        assert len(by_name["alsa_output.0"]["ports"]) == 2
        assert by_name["bluez_output.1"]["is_default"] is True
        assert by_name["bluez_output.1"]["volume_pct"] == 40
        assert len(st["sink_inputs"]) == 1
        assert st["sink_inputs"][0]["app_name"] == "Zen"
        assert st["sink_inputs"][0]["sink"] == 90
        assert st["sink_inputs"][0]["sink_description"] == "soundcore Liberty 4 NC"
        assert len(st["cards"]) == 1
        assert st["cards"][0]["active_profile"] == "duplex"


def test_cli_mutations_call_pactl():
    calls = []

    def fake_cmd(args):
        calls.append(args)
        return True

    with patch.object(pavu_mod, "run_pactl_cmd", side_effect=fake_cmd):
        assert pavu_mod.main(["set-default-sink", "sink_bt"]) == 0
        assert pavu_mod.main(["set-sink-volume", "sink_bt", "85"]) == 0
        assert pavu_mod.main(["set-card-profile", "alsa_card.0", "duplex"]) == 0
        assert pavu_mod.main(["move-sink-input", "100", "sink_bt"]) == 0

    assert ["set-default-sink", "sink_bt"] in calls
    assert ["set-sink-volume", "sink_bt", "85%"] in calls
    assert ["set-card-profile", "alsa_card.0", "duplex"] in calls
    assert ["move-sink-input", "100", "sink_bt"] in calls


def test_cli_mutations_fallback_to_wpctl_when_pactl_fails():
    cli_calls = []
    fake_pw_objects = [
        {
            "id": 44,
            "type": "PipeWire:Interface:Device",
            "info": {
                "props": {"device.name": "alsa_card.0", "media.class": "Audio/Device"},
                "params": {
                    "EnumProfile": [{"index": 1, "name": "duplex"}],
                    "EnumRoute": [{"index": 3, "name": "analog-output-headphones"}],
                },
            },
        },
        {
            "id": 90,
            "type": "PipeWire:Interface:Node",
            "info": {
                "props": {
                    "media.class": "Audio/Sink",
                    "node.name": "sink_bt",
                    "device.id": 44,
                    "card.profile.device": 7,
                    "object.serial": 6031,
                }
            },
        },
        {
            "id": 105,
            "type": "PipeWire:Interface:Node",
            "info": {"props": {"media.class": "Stream/Output/Audio", "node.name": "Zen"}},
        },
    ]

    def fake_cli(args):
        cli_calls.append(args)
        return True

    with (
        patch.object(pavu_mod, "run_pactl_cmd", return_value=False),
        patch.object(pavu_mod, "run_pw_dump", return_value=fake_pw_objects),
        patch.object(pavu_mod, "run_cli_cmd", side_effect=fake_cli),
    ):
        assert pavu_mod.main(["set-default-sink", "sink_bt"]) == 0
        assert pavu_mod.main(["set-sink-volume", "sink_bt", "85"]) == 0
        assert pavu_mod.main(["set-sink-mute", "sink_bt", "toggle"]) == 0
        assert pavu_mod.main(["set-card-profile", "alsa_card.0", "duplex"]) == 0
        assert pavu_mod.main(["move-sink-input", "105", "sink_bt"]) == 0

    assert ["wpctl", "set-default", "90"] in cli_calls
    assert ["wpctl", "set-volume", "90", "0.85"] in cli_calls
    assert ["wpctl", "set-mute", "90", "toggle"] in cli_calls
    assert ["wpctl", "set-profile", "44", "1"] in cli_calls
    assert ["pw-metadata", "-n", "default", "105", "target.node", "90", "Spa:Id"] in cli_calls
