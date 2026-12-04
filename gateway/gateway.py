#!/usr/bin/env python3
"""
Sense Gateway — 本机独立感官网关服务（抓屏 / 可打断流式 TTS / 耳机 VAD+ASR / 焦点与设备路由）

统一为 Antigravity（哈基米）、DSH（大鲸鱼）、SurfCore/QQ（肥鱼）提供本机感官能力：
  - GET  /health           服务与硬件状态
  - GET  /devices          枚举本机音频输入/输出设备（支持后续 QQ 语音通话虚拟声卡路由）
  - POST /config           热更新配置（焦点、打断、设备、音色、陪看阈值，无需重启）
  - POST /mic/start        启动麦克风 VAD+ASR 监听（自动热加载 Paraformer）
  - POST /mic/stop         停止麦克风监听
  - POST /tts              合成并流式播放语音（voxd 8767 + sounddevice.OutputStream，可 20ms 内打断）
  - POST /tts/stop         立即停止当前播音
  - GET  /frame            单帧抓屏或最近变化拼图（返回路径，可选 base64 或 raw jpeg）
  - POST /watch/start      开启后台低成本画面环形缓存（可选主动变化推送）
  - POST /watch/stop       停止后台画面监听
  - GET  /events           SSE 实时事件流（transcript / vad / barge_in / tts_* / screen_changed）
  - GET  /events/poll      JSON 增量轮询（支持 wait_ms 长轮询，给 MCP App / 轻量客户端用）
  - POST /shutdown         优雅退出
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import math
import os
import queue
import re
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import mss
import numpy as np
import sounddevice as sd
import soundfile as sf
import yaml
from PIL import Image, ImageDraw, ImageFont

FFMPEG_EXE = Path(os.environ.get("SENSE_FFMPEG_EXE", "ffmpeg"))

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

# ---------------------------------------------------------------------------
# Paths & Defaults
# ---------------------------------------------------------------------------

BASE_DIR = Path(os.environ.get("SENSE_GATEWAY_HOME", str(Path(__file__).resolve().parent)))
DATA_DIR = BASE_DIR
CACHE_DIR = DATA_DIR / "cache"
FRAMES_DIR = DATA_DIR / "frames"
UPLOAD_DIR = DATA_DIR / "uploads"
UI_DIR = BASE_DIR / "ui"
UI_PROFILE_DIR = BASE_DIR / "ui-profile"
CONFIG_FILE = BASE_DIR / "config.yml"
LEGACY_CONFIG_FILE = BASE_DIR / "config.json"
HOSTS_FILE = BASE_DIR / "hosts.json"
VOLC_FILE = BASE_DIR / "volc_voices.json"
CHAT_FILE = DATA_DIR / "chat.jsonl"
LOG_FILE = BASE_DIR / "gateway.log"
USER_CLOSED_FILE = Path.home() / ".speakdock" / "user-closed.json"
LEGACY_USER_CLOSED_FILE = BASE_DIR / ".user_closed_ts"


def _read_user_closed_state() -> dict[str, Any]:
    try:
        if USER_CLOSED_FILE.is_file():
            data = json.loads(USER_CLOSED_FILE.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict):
                return {
                    "closed_at": int(data.get("closed_at") or 0) or None,
                    "auto_open_times": [int(x) for x in (data.get("auto_open_times") or []) if isinstance(x, (int, float))],
                }
    except Exception:
        pass
    return {"closed_at": None, "auto_open_times": []}


def _write_user_closed_state(closed_at: int | None = None, auto_open_times: list[int] | None = None) -> None:
    try:
        USER_CLOSED_FILE.parent.mkdir(parents=True, exist_ok=True)
        cur = _read_user_closed_state()
        if closed_at is not None:
            cur["closed_at"] = closed_at
        if auto_open_times is not None:
            cur["auto_open_times"] = auto_open_times
        USER_CLOSED_FILE.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def _clear_user_closed_state() -> None:
    try:
        USER_CLOSED_FILE.unlink(missing_ok=True)
    except Exception:
        pass
    try:
        LEGACY_USER_CLOSED_FILE.unlink(missing_ok=True)
    except Exception:
        pass
def _resolve_asr_models_dir() -> Path:
    env_dir = os.environ.get("SENSE_ASR_MODELS", "").strip()
    if env_dir:
        return Path(env_dir).expanduser()
    candidates = [
        BASE_DIR / "asr-models",
        BASE_DIR.parent / "asr-models",
        BASE_DIR.parent / "see-now" / "asr-models",
        BASE_DIR.parent.parent / "sense-gateway" / "asr-models",
        BASE_DIR.parent.parent / "see-now" / "asr-models",
    ]
    for cand in candidates:
        if (cand / "model.int8.onnx").is_file() and (cand / "tokens.txt").is_file() and (cand / "silero_vad.onnx").is_file():
            return cand
    return BASE_DIR / "asr-models"


ASR_MODELS_DIR = _resolve_asr_models_dir()


def apply_data_dir(raw_dir: str | None) -> Path:
    global DATA_DIR, CACHE_DIR, FRAMES_DIR, UPLOAD_DIR, CHAT_FILE
    s = str(raw_dir or "").strip()
    target = Path(s).expanduser() if s else BASE_DIR
    target.mkdir(parents=True, exist_ok=True)
    DATA_DIR = target
    CACHE_DIR = DATA_DIR / "cache"
    FRAMES_DIR = DATA_DIR / "frames"
    UPLOAD_DIR = DATA_DIR / "uploads"
    CHAT_FILE = DATA_DIR / "chat.jsonl"
    for d in (CACHE_DIR, FRAMES_DIR, UPLOAD_DIR):
        d.mkdir(parents=True, exist_ok=True)
    return DATA_DIR

def _read_app_version() -> str:
    for p in (BASE_DIR / "VERSION", BASE_DIR.parent / "VERSION"):
        if p.is_file():
            try:
                v = p.read_text(encoding="utf-8").strip().splitlines()[0].strip()
                if v:
                    return v
            except OSError:
                pass
    for p in (BASE_DIR / "package.json", BASE_DIR.parent / "package.json"):
        if p.is_file():
            try:
                v = str(json.loads(p.read_text(encoding="utf-8")).get("version") or "").strip()
                if v:
                    return v
            except Exception:
                pass
    return "0.5.0"


APP_VERSION = _read_app_version()
DEFAULT_HOST = os.environ.get("SENSE_GATEWAY_HOST", "127.0.0.1")
DEFAULT_PORT = int(os.environ.get("SENSE_GATEWAY_PORT", "8780"))

DEFAULT_CONFIG: dict[str, Any] = {
    "active_target": "antigravity",
    "active_targets": ["antigravity"],
    "callout_routing": True,
    "dsh_session_id": "",
    "feiyu_bridge_url": "http://127.0.0.1:3100",
    "feiyu_session_key": "",
    "feiyu_surfcore_dir": "",
    "barge_in": True,
    "input_device": None,
    "output_device": None,
    "tts_endpoint": "http://127.0.0.1:8767/v1/speak/file",
    "tts_mode": "online",
    "tts_character": "edge:zh-CN-XiaoyiNeural",
    "tts_local_fallback": "sapi:default",
    "tts_voice_by_source": {
        "antigravity": "edge:zh-CN-XiaoyiNeural",
        "dsh": "edge:zh-CN-YunxiNeural",
        "feiyu_qq": "edge:zh-CN-XiaoxiaoNeural",
    },
    "tts_sr": 24000,
    "tts_max_chars": 220,
    "vad_min_silence": 1.5,
    "vad_min_speech": 0.20,
    "rms_floor": 0.030,
    "barge_in_frames": 4,
    "auto_sleep_sec": 180,
    "online_grace_sec": 180,
    "watch_pace": "normal",
    "watch_interval_sec": 2.0,
    "watch_threshold": 0.075,
    "watch_cooldown_sec": 20.0,
    "watch_keepalive_sec": 15.0,
    "watch_max_wakes": 30,
    "watch_max_unacked": 3,
    "watch_region": None,
    "watch_active_notify": False,
    "auto_attach_screen": False,
    "frame_default_width": 798,
    "frame_default_quality": 75,
    "upload_max_dim": 1280,
    "upload_jpeg_quality": 82,
    "upload_compress_threshold_kb": 350,
    "window_default_topmost": True,
    "window_default_opacity": 0.92,
    "close_window_shutdown_gateway": True,
    "onboarding_welcomed": False,
    "chat_display_max_chars": 600,
    "data_dir": "",
    "auto_clean_enabled": False,
    "auto_clean_days": 7,
}

WATCH_PACES: dict[str, dict[str, Any]] = {
    "calm": {
        "label": "🌿 舒缓（文档/阅读）",
        "watch_interval_sec": 3.0,
        "watch_threshold": 0.11,
        "watch_cooldown_sec": 35.0,
        "watch_keepalive_sec": 20.0,
    },
    "normal": {
        "label": "⚖️ 标准（办公/通用）",
        "watch_interval_sec": 2.0,
        "watch_threshold": 0.075,
        "watch_cooldown_sec": 20.0,
        "watch_keepalive_sec": 15.0,
    },
    "dense": {
        "label": "🔥 密集（视频/调试）",
        "watch_interval_sec": 1.2,
        "watch_threshold": 0.05,
        "watch_cooldown_sec": 10.0,
        "watch_keepalive_sec": 10.0,
    },
    "game": {
        "label": "🎮 游戏（防动画误报）",
        "watch_interval_sec": 1.0,
        "watch_threshold": 0.12,
        "watch_cooldown_sec": 18.0,
        "watch_keepalive_sec": 12.0,
    },
}

# 喊名字自动路由正则：严格只匹配【句首呼唤】，避免句中提到"在 DSH 里做插件"误切焦点！
_PREFIX = r"^\s*(?:喂|嘿|哎|那个|嗯+|呃+|啊+|好|请)?[,，、\s]*"
_RE_CALL_BOTH = re.compile(_PREFIX + r"(你们俩|你们两个|都说说|一起说|两边都|大伙|全员|大家)", re.I)

DEFAULT_HOSTS: list[dict[str, Any]] = [
    {
        "id": "antigravity",
        "name": "猫猫",
        "display_name": "哈基米",
        "icon": "🐱",
        "color": "#a78bfa",
        "aliases": ["哈基米", "哈吉米", "哈吉咪", "哈基咪", "猫猫", "反重力", "反重类", "gemini"],
        "can_wake": False,
        "builtin": True,
    },
    {
        "id": "dsh",
        "name": "大鲸鱼",
        "display_name": "大鲸鱼",
        "icon": "🐳",
        "color": "#38bdf8",
        "aliases": ["大鲸鱼", "大金鱼", "大监宇", "大肥鱼", "肥鱼", "dsh", "d s h", "深度求索"],
        "can_wake": True,
        "builtin": True,
    },
    {
        "id": "feiyu_qq",
        "name": "肥鱼",
        "display_name": "肥鱼 QQ",
        "icon": "🐟",
        "color": "#f472b6",
        "aliases": ["qq肥鱼", "小肥鱼"],
        "can_wake": False,
        "builtin": True,
    },
]


class HostRegistry:
    """动态多 AI 宿主注册表：支持任何 MCP/HTTP Agent 动态注册头像、色标、别名与音色。"""

    def __init__(self, bus: EventBus) -> None:
        self.bus = bus
        self._lock = threading.Lock()
        self._hosts: dict[str, dict[str, Any]] = {h["id"]: dict(h) for h in DEFAULT_HOSTS}
        self._load()

    def _load(self) -> None:
        if not HOSTS_FILE.exists():
            return
        try:
            saved = json.loads(HOSTS_FILE.read_text(encoding="utf-8"))
            if isinstance(saved, list):
                for h in saved:
                    hid = str(h.get("id", "")).strip()
                    if hid:
                        merged = dict(self._hosts.get(hid, {}))
                        merged.update(h)
                        self._hosts[hid] = merged
        except Exception as e:
            log(f"[hosts] load failed: {e}")

    def _save(self) -> None:
        try:
            BASE_DIR.mkdir(parents=True, exist_ok=True)
            HOSTS_FILE.write_text(
                json.dumps(list(self._hosts.values()), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception as e:
            log(f"[hosts] save failed: {e}")

    def list_hosts(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(v) for v in self._hosts.values()]

    def register(self, spec: dict[str, Any]) -> dict[str, Any]:
        hid = re.sub(r"[^a-zA-Z0-9_-]", "", str(spec.get("id", "")).strip()).lower()
        if not hid or hid == "all":
            raise ValueError("invalid host id")
        with self._lock:
            cur = dict(self._hosts.get(hid, {"id": hid, "builtin": False}))
            if spec.get("name"):
                cur["name"] = str(spec["name"]).strip()[:24]
            elif "name" not in cur:
                cur["name"] = hid
            cur["display_name"] = str(spec.get("display_name") or cur.get("display_name") or cur["name"])[:32]
            if spec.get("icon"):
                cur["icon"] = str(spec["icon"]).strip()[:4]
            elif "icon" not in cur:
                cur["icon"] = "🤖"
            if spec.get("color"):
                cur["color"] = str(spec["color"]).strip()[:20]
            elif "color" not in cur:
                cur["color"] = "#34d399"
            if isinstance(spec.get("aliases"), list):
                cur["aliases"] = [str(a).strip() for a in spec["aliases"] if str(a).strip()]
            elif "aliases" not in cur:
                cur["aliases"] = [hid, cur["name"]]
            if spec.get("voice") is not None:
                cur["voice"] = str(spec["voice"]).strip()
            if "can_wake" in spec:
                cur["can_wake"] = bool(spec["can_wake"])
            else:
                cur.setdefault("can_wake", False)
            cur["registered_at"] = int(time.time() * 1000)
            self._hosts[hid] = cur
            self._save()
        self.bus.publish("hosts_updated", {"host": cur})
        log(f"[hosts] registered id={hid} name={cur['name']} aliases={cur.get('aliases')}")
        return cur

    def route_callout(self, text: str, current_target: str, enabled: bool = True) -> tuple[str, bool, bool]:
        if not enabled or not text:
            return current_target, False, False
        t = text.strip()
        if _RE_CALL_BOTH.search(t):
            return "all", True, False
        with self._lock:
            hosts = list(self._hosts.values())
        for h in hosts:
            aliases = h.get("aliases") or []
            if not aliases:
                continue
            pat = "|".join(re.escape(a) for a in sorted(aliases, key=len, reverse=True))
            if re.search(_PREFIX + f"({pat})", t, re.I):
                hid = h["id"]
                return hid, False, current_target != hid
        return current_target, False, False


def route_by_callout(text: str, current_target: str, enabled: bool = True) -> tuple[str, bool, bool]:
    """兼容旧单测入口：使用默认注册表做句首点名路由。"""
    if not enabled or not text:
        return current_target, False, False
    t = text.strip()
    if _RE_CALL_BOTH.search(t):
        return "all", True, False
    for h in DEFAULT_HOSTS:
        aliases = h.get("aliases") or []
        if not aliases:
            continue
        pat = "|".join(re.escape(a) for a in sorted(aliases, key=len, reverse=True))
        if re.search(_PREFIX + f"({pat})", t, re.I):
            hid = h["id"]
            return hid, False, current_target != hid
    return current_target, False, False


def log(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    print(line, file=sys.stderr, flush=True)
    try:
        BASE_DIR.mkdir(parents=True, exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Event Bus (SSE + Long-Poll)
# ---------------------------------------------------------------------------


class EventBus:
    def __init__(self, maxlen: int = 300) -> None:
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._seq = 0
        self._events: deque[dict[str, Any]] = deque(maxlen=maxlen)

    @property
    def seq(self) -> int:
        with self._lock:
            return self._seq

    def publish(self, event_type: str, data: dict[str, Any]) -> dict[str, Any]:
        with self._cond:
            self._seq += 1
            ev = {
                "seq": self._seq,
                "type": event_type,
                "ts": int(time.time() * 1000),
                **data,
            }
            self._events.append(ev)
            self._cond.notify_all()
            return ev

    def get_since(self, since: int, wait_ms: int = 0) -> tuple[int, list[dict[str, Any]]]:
        deadline = time.monotonic() + (wait_ms / 1000.0)
        with self._cond:
            while True:
                items = [e for e in self._events if e["seq"] > since]
                if items or wait_ms <= 0:
                    return self._seq, items
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return self._seq, []
                self._cond.wait(timeout=remaining)


# ---------------------------------------------------------------------------
# Unified Chat Stream & Single-Turn Blocking Waiter (DSH §12.2 / §12.3)
# ---------------------------------------------------------------------------


class ChatStore:
    """统一对话气泡流（chat.jsonl）+ 去重阻塞等待 + 待回执单次提醒。"""

    UNREPLIED_EXPIRE_SEC = 180.0
    DISPLAY_MAX_CHARS = 600

    def __init__(self, bus: EventBus) -> None:
        self.bus = bus
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._msg_seq = 0
        self._messages: deque[dict[str, Any]] = deque(maxlen=200)
        self._pending_screen: dict[str, Any] | None = None
        self._stop_token = 0
        self._stop_token_by_target: dict[str, int] = {}
        self._active_client_by_target: dict[str, str] = {}
        self._client_gen_by_target: dict[str, int] = {}
        self._waiters = 0
        self._waiters_by_target: dict[str, int] = {}
        self._last_wait_by_target: dict[str, float] = {}
        self._last_user_seq = 0
        self._last_user_ts = 0.0
        self._last_replied_user_seq = 0
        self._reminded_for_seq = 0
        self._claimed_all_seqs: set[int] = set()
        self._load_tail()

    def _load_tail(self) -> None:
        if not CHAT_FILE.exists():
            return
        try:
            lines = CHAT_FILE.read_text(encoding="utf-8").splitlines()[-100:]
            for line in lines:
                if not line.strip():
                    continue
                item = json.loads(line)
                if isinstance(item, dict) and "msg_seq" in item:
                    self._messages.append(item)
                    self._msg_seq = max(self._msg_seq, int(item["msg_seq"]))
        except Exception as e:
            log(f"[chat] load tail failed: {e}")

    def _persist(self, item: dict[str, Any]) -> None:
        try:
            BASE_DIR.mkdir(parents=True, exist_ok=True)
            with open(CHAT_FILE, "a", encoding="utf-8") as f:
                f.write(json.dumps(item, ensure_ascii=False) + "\n")
        except Exception as e:
            log(f"[chat] persist failed: {e}")

    @property
    def loop_active(self) -> bool:
        with self._lock:
            return self._waiters > 0

    def waiters_snapshot(self, grace_sec: float = 180.0, idle_grace_sec: float = 25.0) -> tuple[dict[str, int], list[str]]:
        now = time.monotonic()
        with self._lock:
            counts = {k: v for k, v in self._waiters_by_target.items() if v > 0}
            online = set(counts.keys())
            kind_map = getattr(self, "_last_wait_kind_by_target", {})
            for k, ts in list(self._last_wait_by_target.items()):
                eff_grace = min(grace_sec, idle_grace_sec) if kind_map.get(k) == "idle" else grace_sec
                if eff_grace > 0 and (now - ts) <= eff_grace:
                    online.add(k)
            return counts, sorted(online)

    def mark_offline(self, target: str) -> None:
        t = str(target or "").strip()
        if not t or t in ("client", "ui_test", "all"):
            return
        with self._cond:
            self._last_wait_by_target.pop(t, None)
            if hasattr(self, "_last_wait_kind_by_target"):
                self._last_wait_kind_by_target.pop(t, None)
            self._cond.notify_all()
        self.bus.publish("loop_state", {"active": self._waiters > 0, "waiters": self._waiters, "target": t, "offline": True})

    def touch_online(self, target: str) -> None:
        t = str(target or "").strip()
        if t and t not in ("client", "ui_test", "all"):
            with self._lock:
                self._last_wait_by_target[t] = time.monotonic()
                if not hasattr(self, "_last_wait_kind_by_target"):
                    self._last_wait_kind_by_target = {}
                self._last_wait_kind_by_target[t] = "active"

    @staticmethod
    def _matches_target(m: dict[str, Any], target: str) -> bool:
        if m.get("broadcast"):
            return True
        m_targets = m.get("targets")
        if isinstance(m_targets, list):
            if len(m_targets) == 0:
                return False
            return target == "all" or target in m_targets
        m_target = m.get("target") or "antigravity"
        return m_target == target or target == "all"

    def unread_for(self, target: str, after_seq: int) -> list[dict[str, Any]]:
        with self._lock:
            out = []
            for m in self._messages:
                if m["msg_seq"] <= after_seq or m["role"] != "user":
                    continue
                if self._matches_target(m, target):
                    out.append({"msg_seq": m["msg_seq"], "kind": m.get("kind"), "text": m.get("text"), "ts": m.get("ts")})
            return out

    @property
    def last_msg_seq(self) -> int:
        with self._lock:
            return self._msg_seq

    def history(self, limit: int = 60) -> dict[str, Any]:
        with self._lock:
            items = list(self._messages)[-max(1, min(200, limit)) :]
            return {
                "ok": True,
                "last_msg_seq": self._msg_seq,
                "loop_active": self._waiters > 0,
                "messages": items,
            }

    def clear(self) -> dict[str, Any]:
        with self._cond:
            self._messages.clear()
            self._pending_screen = None
            self._cond.notify_all()
        self.bus.publish("chat_cleared", {})
        return {"ok": True, "last_msg_seq": self._msg_seq}

    def append_user(
        self,
        text: str,
        kind: str = "voice",
        target: str = "antigravity",
        meta: dict[str, Any] | None = None,
        broadcast: bool = False,
        targets: list[str] | None = None,
        images: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        clean = str(text or "").strip()
        imgs = [x for x in (images or []) if isinstance(x, dict) and x.get("path")]
        if not clean and not imgs:
            return {}
        if not clean and imgs:
            clean = "[图片]"
        with self._cond:
            self._msg_seq += 1
            item: dict[str, Any] = {
                "msg_seq": self._msg_seq,
                "role": "user",
                "kind": kind,
                "text": clean,
                "target": target,
                "broadcast": bool(broadcast),
                "ts": int(time.time() * 1000),
            }
            if targets is not None:
                item["targets"] = list(targets)
            if imgs:
                item["images"] = imgs
            if meta:
                item["meta"] = meta
            self._messages.append(item)
            self._last_user_seq = self._msg_seq
            self._last_user_ts = time.monotonic()
            self._cond.notify_all()
        self._persist(item)
        self.bus.publish("chat_msg", {"message": item})
        return item

    def append_assistant(
        self,
        text: str,
        spoken: str = "",
        source: str = "antigravity",
    ) -> dict[str, Any]:
        raw = str(text or spoken or "").strip()
        if not raw:
            return {}
        if len(raw) > self.DISPLAY_MAX_CHARS:
            raw = raw[: self.DISPLAY_MAX_CHARS].rstrip() + "…"
        with self._cond:
            self._msg_seq += 1
            item: dict[str, Any] = {
                "msg_seq": self._msg_seq,
                "role": "assistant",
                "kind": "spoken" if spoken else "text",
                "text": raw,
                "spoken": spoken,
                "source": source,
                "ts": int(time.time() * 1000),
            }
            self._messages.append(item)
            self._last_replied_user_seq = self._last_user_seq
            self._cond.notify_all()
        self._persist(item)
        self.bus.publish("chat_msg", {"message": item})
        return item

    def notify_screen_changed(self, info: dict[str, Any]) -> None:
        with self._cond:
            self._pending_screen = info
            self._cond.notify_all()

    def request_stop_loop(self, reason: str = "user_button", target: str | None = None) -> dict[str, Any]:
        with self._cond:
            if target and target != "all":
                tok = self._stop_token_by_target.get(target, 0) + 1
                self._stop_token_by_target[target] = tok
                self._last_wait_by_target.pop(target, None)
            else:
                self._stop_token += 1
                tok = self._stop_token
                self._last_wait_by_target.clear()
            self._cond.notify_all()
        self.bus.publish("loop_stop", {"reason": reason, "target": target or "all", "token": tok})
        return {"ok": True, "token": tok, "target": target or "all", "reason": reason}

    def wait_input(
        self,
        after_seq: int = 0,
        target: str = "antigravity",
        timeout_sec: float = 45.0,
        claim_all: bool = True,
        client_id: str = "",
    ) -> dict[str, Any]:
        timeout = max(1.0, min(110.0, float(timeout_sec)))
        deadline = time.monotonic() + timeout

        with self._cond:
            start_stop_token = self._stop_token
            start_target_stop = self._stop_token_by_target.get(target, 0)
            my_client_gen = self._client_gen_by_target.get(target, 0)
            if client_id:
                prev_cid = self._active_client_by_target.get(target)
                if prev_cid and prev_cid != client_id:
                    my_client_gen += 1
                    self._client_gen_by_target[target] = my_client_gen
                    self._active_client_by_target[target] = client_id
                    self._cond.notify_all()
                else:
                    self._active_client_by_target[target] = client_id
            self._waiters += 1
            self._waiters_by_target[target] = self._waiters_by_target.get(target, 0) + 1
            self._last_wait_by_target[target] = time.monotonic()
            if not hasattr(self, "_last_wait_kind_by_target"):
                self._last_wait_kind_by_target = {}
            self._last_wait_kind_by_target[target] = "active"
            exit_kind = "active"
            self.bus.publish(
                "loop_state",
                {"active": True, "waiters": self._waiters, "target": target},
            )
            try:
                # 坑 1 & 2：检查上一条用户消息是否漏回执（3 分钟内且最多提醒一次）
                unreplied_reminder = None
                if (
                    self._last_user_seq > 0
                    and self._last_user_seq > self._last_replied_user_seq
                    and self._last_user_seq <= after_seq
                    and self._reminded_for_seq != self._last_user_seq
                    and (time.monotonic() - self._last_user_ts) <= self.UNREPLIED_EXPIRE_SEC
                ):
                    self._reminded_for_seq = self._last_user_seq
                    unreplied_reminder = (
                        "上一条用户消息尚未通过 sense_speak 回复，请先简短语音回应用户，再继续等待。"
                    )

                while True:
                    if client_id and self._client_gen_by_target.get(target, 0) != my_client_gen:
                        return {
                            "ok": True,
                            "status": "replaced",
                            "target": target,
                            "next_seq": self._msg_seq,
                            "reason": "replaced_by_new_session",
                        }
                    if (
                        self._stop_token != start_stop_token
                        or self._stop_token_by_target.get(target, 0) != start_target_stop
                    ):
                        return {
                            "ok": True,
                            "status": "stop",
                            "target": target,
                            "next_seq": self._msg_seq,
                            "reason": "stop_requested",
                        }

                    unread = []
                    for m in self._messages:
                        if m["msg_seq"] <= after_seq or m["role"] != "user":
                            continue
                        m_targets = m.get("targets")
                        if m.get("broadcast"):
                            unread.append(m)
                        elif isinstance(m_targets, list):
                            if len(m_targets) > 0 and (target == "all" or target in m_targets):
                                unread.append(m)
                        else:
                            m_target = m.get("target") or "antigravity"
                            if m_target == target or target == "all":
                                unread.append(m)
                            elif m_target == "all":
                                # 防双响语义：非显式广播的 target=all 且 claim_all=True 时，仅第一个取走的宿主消费
                                if not claim_all or m["msg_seq"] not in self._claimed_all_seqs:
                                    unread.append(m)
                    if unread:
                        if claim_all:
                            for m in unread:
                                if (m.get("target") or "") == "all" and not m.get("broadcast"):
                                    self._claimed_all_seqs.add(m["msg_seq"])
                        next_seq = unread[-1]["msg_seq"]
                        return {
                            "ok": True,
                            "status": "message",
                            "next_seq": next_seq,
                            "messages": unread,
                            "unreplied_reminder": unreplied_reminder,
                        }

                    if self._pending_screen is not None:
                        sc = self._pending_screen
                        if target == "all" or sc.get("target") in (target, "all"):
                            self._pending_screen = None
                            return {
                                "ok": True,
                                "status": "screen_changed",
                                "next_seq": self._msg_seq,
                                "screen": sc,
                                "unreplied_reminder": unreplied_reminder,
                            }

                    if unreplied_reminder:
                        return {
                            "ok": True,
                            "status": "reminder",
                            "next_seq": self._msg_seq,
                            "unreplied_reminder": unreplied_reminder,
                        }

                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        exit_kind = "idle"
                        return {
                            "ok": True,
                            "status": "idle",
                            "next_seq": self._msg_seq,
                        }
                    self._cond.wait(timeout=remaining)
            finally:
                self._waiters = max(0, self._waiters - 1)
                cur_t = max(0, self._waiters_by_target.get(target, 1) - 1)
                if cur_t > 0:
                    self._waiters_by_target[target] = cur_t
                else:
                    self._waiters_by_target.pop(target, None)
                if (
                    self._stop_token == start_stop_token
                    and self._stop_token_by_target.get(target, 0) == start_target_stop
                ):
                    self._last_wait_by_target[target] = time.monotonic()
                    self._last_wait_kind_by_target[target] = exit_kind
                else:
                    self._last_wait_by_target.pop(target, None)
                    self._last_wait_kind_by_target.pop(target, None)
                self.bus.publish(
                    "loop_state",
                    {"active": self._waiters > 0, "waiters": self._waiters, "target": target},
                )


# ---------------------------------------------------------------------------
# Markdown / Text Sanitizer for Spoken TTS
# ---------------------------------------------------------------------------


def clean_text_for_speech(text: str, clean_markdown: bool = True, max_chars: int = 120) -> str:
    t = str(text or "")
    if clean_markdown:
        # Remove fenced code blocks
        t = re.sub(r"```[\s\S]*?```", " 代码片段已省略。", t)
        # Replace markdown links [label](url) -> label
        t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", t)
        # Remove bare URLs
        t = re.sub(r"https?://\S+", "", t)
        # Remove inline backticks and markdown symbols
        t = re.sub(r"[`*_~#>|]", " ", t)
        # Remove Kaomoji / decorative parenthetical actions only if overly noisy? Keep natural text.
    t = re.sub(r"\s+", " ", t).strip()
    if max_chars > 0 and len(t) > max_chars:
        cut = t[:max_chars]
        m = re.match(r"^[\s\S]*[。！？!?…；;]", cut)
        t = (m.group(0) if m else cut).strip()
        if not t.endswith(("。", "！", "？", "!", "?", "…")):
            t += "…"
    return t


# ---------------------------------------------------------------------------
# Interruptible Streaming Audio Player (sounddevice.OutputStream)
# ---------------------------------------------------------------------------


class AudioPlayer:
    """流式可控播放器：用 sounddevice.OutputStream 替代 winsound，可在 ~20ms 内随时打断。"""

    def __init__(self, bus: EventBus, chat: ChatStore, get_config) -> None:
        self.bus = bus
        self.chat = chat
        self.get_config = get_config
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._play_thread: threading.Thread | None = None
        self._speaking = False
        self._current_text = ""
        self._current_source = ""
        self._queue: deque[dict[str, Any]] = deque(maxlen=4)
        self._barge_in_count = 0
        self._last_play_end_ts = 0.0
        CACHE_DIR.mkdir(parents=True, exist_ok=True)

    @property
    def speaking(self) -> bool:
        return self._speaking

    @property
    def last_play_end_ts(self) -> float:
        return self._last_play_end_ts

    @property
    def barge_in_count(self) -> int:
        return self._barge_in_count

    def _cache_path(self, text: str, endpoint: str, character: str, sr: int) -> Path:
        key = hashlib.sha1(
            json.dumps([endpoint, character, sr, text], ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        return CACHE_DIR / f"{key}.wav"

    def probe_voxd(self) -> bool:
        cfg = self.get_config()
        endpoint = cfg["tts_endpoint"]
        probe_url = re.sub(r"/v1/speak/file/?$", "/", endpoint)
        try:
            req = urllib.request.Request(probe_url, method="GET")
            with urllib.request.urlopen(req, timeout=2.0) as resp:
                return resp.status < 500
        except Exception:
            return False

    def list_voices(self) -> list[dict[str, Any]]:
        voices: list[dict[str, Any]] = []
        # 1. Dynamic voxd 8767 voices
        cfg = self.get_config()
        base_url = re.sub(r"/v1/speak/file/?$", "", cfg["tts_endpoint"]).rstrip("/")
        voxd_found = set()
        try:
            with urllib.request.urlopen(f"{base_url}/v1/voices", timeout=2.0) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                for v in data.get("voices", []):
                    vid = str(v.get("id", "")).strip()
                    if not vid:
                        continue
                    voxd_found.add(vid)
                    is_local = "cloud" not in vid.lower()
                    voices.append(
                        {
                            "id": f"voxd:{vid}",
                            "engine": "voxd",
                            "kind": "local" if is_local else "online",
                            "label": f"{'💻 本地 Piper' if is_local else '☁️ 火山云端'} · {vid}",
                            "desc": str(v.get("desc", "")),
                        }
                    )
        except Exception:
            pass
        if "age12-cloud" not in voxd_found:
            voices.append({"id": "voxd:age12-cloud", "engine": "voxd", "kind": "online", "label": "☁️ 火山云端 · age12-cloud (小语)", "desc": "火山声音复刻"})
        if "huayan" not in voxd_found:
            voices.append({"id": "voxd:huayan", "engine": "voxd", "kind": "local", "label": "💻 本地 Piper · huayan", "desc": "本地免费离线兜底"})

        # 2. Free Online Edge Neural Voices
        voices.extend(
            [
                {"id": "edge:zh-CN-XiaoyiNeural", "engine": "edge", "kind": "online", "label": "🌐 Edge 在线 · 晓伊（活泼少女）", "desc": "免费神经网络女声，推荐给猫猫"},
                {"id": "edge:zh-CN-XiaoxiaoNeural", "engine": "edge", "kind": "online", "label": "🌐 Edge 在线 · 晓晓（温柔自然）", "desc": "免费神经网络女声"},
                {"id": "edge:zh-CN-YunxiNeural", "engine": "edge", "kind": "online", "label": "🌐 Edge 在线 · 云希（阳光男声）", "desc": "免费神经网络男声"},
                {"id": "edge:zh-CN-YunjianNeural", "engine": "edge", "kind": "online", "label": "🌐 Edge 在线 · 云健（沉稳男声）", "desc": "免费神经网络男声"},
                {"id": "edge:zh-CN-liaoning-XiaobeiNeural", "engine": "edge", "kind": "online", "label": "🌐 Edge 在线 · 晓北（东北活泼）", "desc": "免费特色方言女声"},
            ]
        )

        # 3. Zero-dependency Windows SAPI Local Fallback
        for item in self.load_volc_voices():
            voices.append(
                {
                    "id": f"volc:{item['id']}",
                    "engine": "volc",
                    "kind": "online",
                    "label": f"☁️ 我的复刻 · {item.get('name') or item['id']}",
                    "desc": "火山引擎声音复刻（自有 API）",
                }
            )
        voices.append(
            {
                "id": "sapi:zh-CN",
                "engine": "sapi",
                "kind": "local",
                "label": "💻 Windows 本地 · Huihui（零依赖离线）",
                "desc": "系统自带离线语音，断网零依赖保底",
            }
        )
        return voices

    def _parse_voice_spec(self, voice_spec: str) -> tuple[str, str]:
        s = str(voice_spec or "").strip()
        if ":" in s:
            eng, name = s.split(":", 1)
            return eng.strip().lower(), name.strip()
        return "voxd", (s or "age12-cloud")

    def _is_online_voice(self, engine: str, name: str) -> bool:
        if engine in ("edge", "volc"):
            return True
        if engine == "sapi":
            return False
        return "cloud" in name.lower()

    # ------------------------------------------------------------------
    # 火山引擎声音复刻（用户自带 AppID / Access Token / 音色 ID，直连 openspeech）
    # 凭据单独存放在 volc_voices.json，绝不进入 /health 或 /config 输出
    # ------------------------------------------------------------------
    def load_volc_voices(self) -> list[dict[str, Any]]:
        try:
            if VOLC_FILE.exists():
                data = json.loads(VOLC_FILE.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    return [d for d in data if isinstance(d, dict) and d.get("id")]
        except Exception as e:
            log(f"[volc] load failed: {e}")
        return []

    def save_volc_voices(self, items: list[dict[str, Any]]) -> None:
        VOLC_FILE.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")

    @staticmethod
    def mask_volc(item: dict[str, Any]) -> dict[str, Any]:
        tok = str(item.get("token", ""))
        return {
            "id": item.get("id"),
            "voice_id": f"volc:{item.get('id')}",
            "name": item.get("name") or item.get("id"),
            "appid": item.get("appid", ""),
            "speaker_id": item.get("speaker_id", ""),
            "cluster": item.get("cluster", "volcano_icl"),
            "token_masked": (tok[:3] + "****" + tok[-3:]) if len(tok) > 8 else ("****" if tok else ""),
        }

    def upsert_volc_voice(self, spec: dict[str, Any]) -> dict[str, Any]:
        appid = str(spec.get("appid", "")).strip()
        speaker = str(spec.get("speaker_id", "")).strip()
        token = str(spec.get("token", "")).strip()
        name = str(spec.get("name", "")).strip() or speaker
        cluster = str(spec.get("cluster", "")).strip() or "volcano_icl"
        slug = re.sub(r"[^a-zA-Z0-9_-]", "", str(spec.get("id", "")).strip() or speaker).lower()[:40]
        if not slug:
            raise ValueError("缺少音色 ID（speaker_id）")
        items = self.load_volc_voices()
        existing = next((x for x in items if x.get("id") == slug), None)
        if not token and existing:
            token = existing.get("token", "")
        if not appid or not speaker or not token:
            raise ValueError("AppID、Access Token、音色 ID 三项均不能为空")
        item = {"id": slug, "name": name, "appid": appid, "token": token, "speaker_id": speaker, "cluster": cluster}
        items = [x for x in items if x.get("id") != slug] + [item]
        self.save_volc_voices(items)
        return self.mask_volc(item)

    def delete_volc_voice(self, slug: str) -> bool:
        items = self.load_volc_voices()
        kept = [x for x in items if x.get("id") != slug]
        self.save_volc_voices(kept)
        return len(kept) != len(items)

    def _synth_volc(self, text: str, slug: str, rate: int, cache_file: Path) -> int:
        item = next((x for x in self.load_volc_voices() if x.get("id") == slug), None)
        if not item:
            raise RuntimeError(f"volc voice not configured: {slug}")
        payload = {
            "app": {"appid": item["appid"], "token": item["token"], "cluster": item.get("cluster") or "volcano_icl"},
            "user": {"uid": "sense-gateway"},
            "audio": {
                "voice_type": item["speaker_id"],
                "encoding": "wav",
                "rate": int(rate),
                "speed_ratio": 1.0,
            },
            "request": {
                "reqid": hashlib.md5(f"{time.time()}-{text}".encode("utf-8")).hexdigest(),
                "text": text,
                "operation": "query",
            },
        }
        req = urllib.request.Request(
            "https://openspeech.bytedance.com/api/v1/tts",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json; charset=utf-8", "Authorization": f"Bearer;{item['token']}"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=15.0) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", errors="ignore")[:200]
            raise RuntimeError(f"volc HTTP {e.code}: {detail}") from e
        if int(data.get("code", -1)) != 3000 or not data.get("data"):
            raise RuntimeError(f"volc error code={data.get('code')} msg={str(data.get('message', ''))[:160]}")
        audio = base64.b64decode(data["data"])
        if len(audio) <= 44:
            raise RuntimeError("volc returned empty audio")
        cache_file.write_bytes(audio)
        return int(sf.info(str(cache_file)).duration * 1000)

    def _synth_voxd(self, text: str, char: str, rate: int, cache_file: Path) -> int:
        cfg = self.get_config()
        endpoint = cfg["tts_endpoint"]
        payload = json.dumps(
            {
                "text": text,
                "format": "wav",
                "sr": rate,
                "cache": True,
                "character": char,
            },
            ensure_ascii=False,
        ).encode("utf-8")
        req = urllib.request.Request(
            endpoint,
            data=payload,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=15.0) as resp:
                wav_bytes = resp.read()
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", errors="ignore")[:200]
            raise RuntimeError(f"voxd HTTP {e.code}: {detail}") from e
        except Exception as e:
            raise RuntimeError(f"voxd request failed: {e}") from e
        if len(wav_bytes) <= 44:
            raise RuntimeError("voxd returned empty wav (<=44 bytes)")
        cache_file.write_bytes(wav_bytes)
        return int(sf.info(str(cache_file)).duration * 1000)

    def _synth_edge(self, text: str, voice_name: str, rate: int, cache_file: Path) -> int:
        import edge_tts

        tmp_mp3 = cache_file.with_suffix(".mp3")

        async def _gen() -> None:
            comm = edge_tts.Communicate(text, voice_name)
            await comm.save(str(tmp_mp3))

        try:
            asyncio.run(_gen())
            if not tmp_mp3.exists() or tmp_mp3.stat().st_size < 100:
                raise RuntimeError("edge-tts produced empty audio")
            if not FFMPEG_EXE.exists():
                raise FileNotFoundError(f"ffmpeg missing for edge-tts decode: {FFMPEG_EXE}")
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            proc = subprocess.run(
                [
                    str(FFMPEG_EXE),
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-y",
                    "-i",
                    str(tmp_mp3),
                    "-ar",
                    str(rate),
                    "-ac",
                    "1",
                    "-f",
                    "wav",
                    str(cache_file),
                ],
                capture_output=True,
                timeout=12.0,
                creationflags=creationflags,
            )
            if proc.returncode != 0 or not cache_file.exists():
                raise RuntimeError(f"ffmpeg edge decode failed: {proc.stderr.decode('utf-8', errors='ignore')[:160]}")
            return int(sf.info(str(cache_file)).duration * 1000)
        finally:
            tmp_mp3.unlink(missing_ok=True)

    def _synth_sapi(self, text: str, voice_hint: str, rate: int, cache_file: Path) -> int:
        if os.name != "nt":
            raise RuntimeError("Windows SAPI only available on Windows")
        ps = (
            "$ErrorActionPreference='Stop';"
            "Add-Type -AssemblyName System.Speech;"
            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer;"
            "$t = [System.Text.Encoding]::UTF8.GetString([System.Convert]::FromBase64String($env:SENSE_TTS_B64));"
            "$s.Rate = 1;"
            "$s.SetOutputToWaveFile($env:SENSE_TTS_OUT);"
            "$s.Speak($t);"
            "$s.Dispose();"
        )
        env = dict(os.environ)
        env["SENSE_TTS_B64"] = base64.b64encode(text.encode("utf-8")).decode("ascii")
        env["SENSE_TTS_OUT"] = str(cache_file)
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command", ps],
            env=env,
            capture_output=True,
            timeout=15.0,
            creationflags=creationflags,
        )
        if proc.returncode != 0 or not cache_file.exists() or cache_file.stat().st_size <= 44:
            raise RuntimeError(f"sapi synth failed: {proc.stderr.decode('utf-8', errors='ignore')[:160]}")
        return int(sf.info(str(cache_file)).duration * 1000)

    def synth(self, text: str, character: str | None = None, sr: int | None = None, preview: bool = False) -> tuple[Path, bool, int, str]:
        cfg = self.get_config()
        rate = int(sr or cfg["tts_sr"])
        mode = str(cfg.get("tts_mode", "online")).lower()
        requested = character or cfg["tts_character"]
        eng, name = self._parse_voice_spec(requested)

        candidates: list[tuple[str, str]] = []
        if mode == "local" and not preview and self._is_online_voice(eng, name):
            fb_eng, fb_name = self._parse_voice_spec(cfg.get("tts_local_fallback", "voxd:huayan"))
            candidates.append((fb_eng, fb_name))
        else:
            candidates.append((eng, name))
            fb_eng, fb_name = self._parse_voice_spec(cfg.get("tts_local_fallback", "voxd:huayan"))
            if (fb_eng, fb_name) != (eng, name):
                candidates.append((fb_eng, fb_name))
        if ("sapi", "zh-CN") not in candidates:
            candidates.append(("sapi", "zh-CN"))

        last_err: Exception | None = None
        for c_eng, c_name in candidates:
            spec_id = f"{c_eng}:{c_name}"
            cache_file = self._cache_path(text, f"engine:{c_eng}", c_name, rate)
            if cache_file.exists() and cache_file.stat().st_size > 44:
                info = sf.info(str(cache_file))
                return cache_file, True, int(info.duration * 1000), spec_id
            try:
                if c_eng == "edge":
                    dur = self._synth_edge(text, c_name, rate, cache_file)
                elif c_eng == "volc":
                    dur = self._synth_volc(text, c_name, rate, cache_file)
                elif c_eng == "sapi":
                    dur = self._synth_sapi(text, c_name, rate, cache_file)
                else:
                    dur = self._synth_voxd(text, c_name, rate, cache_file)
                return cache_file, False, dur, spec_id
            except Exception as e:
                last_err = e
                log(f"[tts] engine {spec_id} failed, trying fallback: {e}")

        raise RuntimeError(f"All TTS engines failed: {last_err}")

    def stop(self, reason: str = "manual", clear_queue: bool = True) -> bool:
        was_speaking = False
        with self._lock:
            was_speaking = self._speaking
            self._stop_event.set()
            if clear_queue:
                self._queue.clear()
            if was_speaking and reason == "barge_in":
                self._barge_in_count += 1
        if was_speaking:
            log(f"[tts] interrupted reason={reason}")
            self.bus.publish("tts_interrupted", {"reason": reason})
            if reason == "barge_in":
                self.bus.publish("barge_in", {"count": self._barge_in_count})
        return was_speaking

    def _start_play_item(self, item: dict[str, Any]) -> None:
        wav_path = item["wav_path"]
        spoken = item["spoken"]
        duration_ms = item["duration_ms"]
        synth_ms = item["synth_ms"]
        cached = item["cached"]
        source = item["source"]
        out_dev = item["out_dev"]

        data, file_sr = sf.read(str(wav_path), dtype="float32", always_2d=True)

        with self._lock:
            self._stop_event.clear()
            self._speaking = True
            self._current_text = spoken
            self._current_source = source

            def _run() -> None:
                channels = data.shape[1]
                blocksize = 512  # ~21ms at 24kHz -> ultra-fast interrupt
                idx = 0
                total = len(data)
                try:
                    self.bus.publish(
                        "tts_start",
                        {
                            "text": spoken,
                            "duration_ms": duration_ms,
                            "cached": cached,
                            "source": source,
                        },
                    )
                    log(
                        f"[tts] play start source={source} len={len(spoken)} synth={synth_ms}ms "
                        f"dur={duration_ms}ms cached={int(cached)}"
                    )
                    with sd.OutputStream(
                        samplerate=file_sr,
                        channels=channels,
                        dtype="float32",
                        device=out_dev,
                        blocksize=blocksize,
                    ) as stream:
                        while idx < total and not self._stop_event.is_set():
                            end = min(idx + blocksize, total)
                            chunk = data[idx:end]
                            stream.write(chunk)
                            idx = end
                except Exception as e:
                    log(f"[tts] playback error: {e}")
                    self.bus.publish("tts_error", {"error": str(e)})
                finally:
                    aborted = self._stop_event.is_set() and idx < total
                    next_item = None
                    with self._lock:
                        self._speaking = False
                        self._current_text = ""
                        self._current_source = ""
                        self._last_play_end_ts = time.monotonic()
                        if not aborted and self._queue:
                            next_item = self._queue.popleft()
                    self.bus.publish("tts_end", {"text": spoken, "source": source, "aborted": aborted})
                    log(f"[tts] play end source={source} aborted={int(aborted)}")
                    if next_item is not None:
                        self._start_play_item(next_item)

            t = threading.Thread(target=_run, name="tts-player", daemon=True)
            self._play_thread = t
            t.start()

    def speak(
        self,
        text: str,
        character: str | None = None,
        interrupt: bool = True,
        clean_markdown: bool = True,
        max_chars: int | None = None,
        source: str = "client",
        display_text: str | None = None,
        record_chat: bool = True,
        preview: bool = False,
    ) -> dict[str, Any]:
        cfg = self.get_config()
        limit = cfg["tts_max_chars"] if max_chars is None else int(max_chars)
        spoken = clean_text_for_speech(text, clean_markdown=clean_markdown, max_chars=limit)
        if not spoken:
            return {"ok": False, "error": "empty text after cleaning"}

        voice_map = cfg.get("tts_voice_by_source") or {}
        eff_char = character or voice_map.get(source) or cfg["tts_character"]

        t0 = time.monotonic()
        wav_path, cached, duration_ms, used_voice = self.synth(spoken, character=eff_char, preview=preview)
        synth_ms = int((time.monotonic() - t0) * 1000)

        if record_chat and source != "ui_test":
            self.chat.append_assistant(text=display_text or text, spoken=spoken, source=source)
            self.chat.touch_online(source)

        item = {
            "wav_path": wav_path,
            "spoken": spoken,
            "duration_ms": duration_ms,
            "synth_ms": synth_ms,
            "cached": cached,
            "source": source,
            "out_dev": cfg.get("output_device"),
        }

        # 跨宿主排麦不互掐：如果是另一个 AI 正在播报，自动排在它后面；同源或显式 force 则替换自己
        with self._lock:
            other_source_busy = self._speaking and self._current_source and self._current_source != source
            if other_source_busy or (self._speaking and not interrupt):
                self._queue.append(item)
                qlen = len(self._queue)
                log(f"[tts] queued source={source} behind={self._current_source} qlen={qlen}")
                return {
                    "ok": True,
                    "spoken_text": spoken,
                    "voice": used_voice,
                    "duration_ms": duration_ms,
                    "synth_ms": synth_ms,
                    "cached": cached,
                    "queued": True,
                    "queue_len": qlen,
                    "interrupted_prev": False,
                }

        interrupted_prev = False
        if interrupt:
            interrupted_prev = self.stop(reason="preempt", clear_queue=False)
            t_prev = self._play_thread
            if t_prev and t_prev.is_alive():
                t_prev.join(timeout=0.5)

        self._start_play_item(item)

        return {
            "ok": True,
            "spoken_text": spoken,
            "voice": used_voice,
            "duration_ms": duration_ms,
            "synth_ms": synth_ms,
            "cached": cached,
            "queued": False,
            "interrupted_prev": interrupted_prev,
        }


# ---------------------------------------------------------------------------
# Microphone VAD + Paraformer ASR Listener (with Instant Headset Barge-In)
# ---------------------------------------------------------------------------


class MicListener:
    def __init__(self, bus: EventBus, chat: ChatStore, player: AudioPlayer, hosts: HostRegistry, get_config) -> None:
        self.bus = bus
        self.chat = chat
        self.player = player
        self.hosts = hosts
        self.get_config = get_config
        self._lock = threading.Lock()
        self._running = False
        self._asr_loaded = False
        self._asr_loading = False
        self._rec = None
        self._punct = None
        self._stop_event = threading.Event()
        self._capture_thread: threading.Thread | None = None
        self._decode_thread: threading.Thread | None = None
        self._seg_queue: queue.Queue[np.ndarray | None] = queue.Queue(maxsize=16)
        self._last_error = ""
        self._speech_active = False

    @property
    def running(self) -> bool:
        return self._running

    @property
    def asr_loaded(self) -> bool:
        return self._asr_loaded

    @property
    def asr_models_ok(self) -> bool:
        return all(
            (ASR_MODELS_DIR / fn).is_file()
            for fn in ("model.int8.onnx", "tokens.txt", "silero_vad.onnx")
        )

    @property
    def speech_active(self) -> bool:
        return self._speech_active

    @property
    def last_error(self) -> str:
        return self._last_error

    def _ensure_asr(self) -> None:
        if self._rec is not None:
            return
        with self._lock:
            if self._rec is not None:
                return
            self._asr_loading = True
        try:
            import sherpa_onnx

            model_path = ASR_MODELS_DIR / "model.int8.onnx"
            tokens_path = ASR_MODELS_DIR / "tokens.txt"
            vad_path = ASR_MODELS_DIR / "silero_vad.onnx"
            for p in (model_path, tokens_path, vad_path):
                if not p.exists():
                    raise FileNotFoundError(
                        f"ASR model file missing: {p} "
                        f"(请先运行 gateway/scripts/setup.ps1 下载语音模型，或设置环境变量 SENSE_ASR_MODELS 指向模型目录)"
                    )

            t0 = time.monotonic()
            log(f"[asr] loading paraformer from {ASR_MODELS_DIR} ...")
            rec = sherpa_onnx.OfflineRecognizer.from_paraformer(
                paraformer=str(model_path),
                tokens=str(tokens_path),
                num_threads=4,
                sample_rate=16000,
            )
            punct = None
            p_model = ASR_MODELS_DIR / "punct" / "model.onnx"
            p_vocab = ASR_MODELS_DIR / "punct" / "tokens.json"
            if p_model.exists() and p_vocab.exists():
                try:
                    punct = sherpa_onnx.OfflinePunctuation(
                        sherpa_onnx.OfflinePunctuationConfig(
                            model=sherpa_onnx.OfflinePunctuationModelConfig(ct_transformer=str(p_model))
                        )
                    )
                except Exception as exc:
                    log(f"[asr] punct skipped: {exc}")

            with self._lock:
                self._rec = rec
                self._punct = punct
                self._asr_loaded = True
            log(f"[asr] ready in {time.monotonic() - t0:.2f}s")
        finally:
            with self._lock:
                self._asr_loading = False

    def _decode_samples(self, samples: np.ndarray) -> str:
        s = self._rec.create_stream()
        s.accept_waveform(16000, samples)
        self._rec.decode_stream(s)
        text = (s.result.text or "").strip()
        if text and self._punct:
            try:
                text = self._punct.add_punctuation(text).strip()
            except Exception:
                pass
        return text

    def start(self) -> dict[str, Any]:
        with self._lock:
            if self._running:
                return {"ok": True, "already_running": True}
            self._last_error = ""
            self._stop_event.clear()

        self._ensure_asr()
        cfg = self.get_config()

        import sherpa_onnx

        vad_cfg = sherpa_onnx.VadModelConfig()
        vad_cfg.silero_vad.model = str(ASR_MODELS_DIR / "silero_vad.onnx")
        vad_cfg.silero_vad.min_silence_duration = float(cfg.get("vad_min_silence", 0.45))
        vad_cfg.silero_vad.min_speech_duration = float(cfg.get("vad_min_speech", 0.20))
        vad_cfg.sample_rate = 16000
        vad = sherpa_onnx.VoiceActivityDetector(vad_cfg, buffer_size_in_seconds=30)

        audio_q: queue.Queue[np.ndarray] = queue.Queue(maxsize=128)
        in_dev = cfg.get("input_device")

        # Drain stale segments
        while not self._seg_queue.empty():
            try:
                self._seg_queue.get_nowait()
            except queue.Empty:
                break

        def _decode_worker() -> None:
            while not self._stop_event.is_set():
                try:
                    seg = self._seg_queue.get(timeout=0.3)
                except queue.Empty:
                    continue
                if seg is None:
                    break
                cur_cfg = self.get_config()
                dur_ms = int(len(seg) / 16.0)
                rms = float(np.sqrt(np.mean(seg * seg))) if len(seg) else 0.0
                if dur_ms < 220 or rms < float(cur_cfg.get("rms_floor", 0.002)):
                    log(f"[mic] drop short/quiet dur={dur_ms}ms rms={rms:.5f}")
                    continue
                t0 = time.monotonic()
                try:
                    text = self._decode_samples(seg)
                except Exception as e:
                    log(f"[mic] decode error: {e}")
                    continue
                asr_ms = int((time.monotonic() - t0) * 1000)
                if not text:
                    log(f"[mic] empty decode dur={dur_ms}ms rms={rms:.5f} asr={asr_ms}ms")
                    continue
                raw_targets = cur_cfg.get("active_targets")
                if isinstance(raw_targets, list):
                    cur_targets = [str(x).strip() for x in raw_targets if str(x).strip()]
                else:
                    fallback_t = str(cur_cfg.get("active_target", "antigravity") or "").strip()
                    cur_targets = [fallback_t] if fallback_t else []
                base_target = cur_targets[0] if cur_targets else ""
                target, is_broadcast, switched = self.hosts.route_callout(
                    text, base_target, enabled=bool(cur_cfg.get("callout_routing", True))
                )
                eff_targets: list[str] | None
                if is_broadcast:
                    eff_targets = None
                elif switched:
                    cur_cfg["active_target"] = target
                    cur_cfg["active_targets"] = [target]
                    eff_targets = [target]
                    log(f"[route] callout switched active_targets -> {eff_targets}")
                    self.bus.publish("focus_switched", {"target": target, "targets": eff_targets, "by": "callout"})
                else:
                    eff_targets = list(cur_targets)
                    target = eff_targets[0] if eff_targets else ""
                log(
                    f"[mic] transcript target={target} targets={eff_targets} broadcast={int(is_broadcast)} "
                    f"dur={dur_ms}ms rms={rms:.4f} asr={asr_ms}ms len={len(text)}"
                )
                msg = self.chat.append_user(
                    text=text,
                    kind="voice",
                    target=target,
                    targets=eff_targets,
                    broadcast=is_broadcast,
                    meta={"duration_ms": dur_ms, "rms": round(rms, 5), "asr_ms": asr_ms},
                )
                self.bus.publish(
                    "transcript",
                    {
                        "text": text,
                        "target": target,
                        "targets": eff_targets,
                        "broadcast": is_broadcast,
                        "msg_seq": msg.get("msg_seq"),
                        "duration_ms": dur_ms,
                        "rms": round(rms, 5),
                        "asr_ms": asr_ms,
                    },
                )

        def _capture_worker() -> None:
            sr = 16000
            chunk_samples = 512  # 32ms frame matching Silero VAD native window
            barge_frames = 0
            was_speech = False

            def _cb(indata, frames, time_info, status) -> None:
                if status:
                    pass
                mono = indata[:, 0].copy()
                try:
                    audio_q.put_nowait(mono)
                except queue.Full:
                    pass

            try:
                with sd.InputStream(
                    samplerate=sr,
                    channels=1,
                    dtype="float32",
                    blocksize=chunk_samples,
                    device=in_dev,
                    callback=_cb,
                ):
                    log(f"[mic] listening started device={in_dev}")
                    self.bus.publish("mic_state", {"running": True, "input_device": in_dev})
                    while not self._stop_event.is_set():
                        try:
                            frame = audio_q.get(timeout=0.2)
                        except queue.Empty:
                            continue

                        vad.accept_waveform(frame)
                        is_speech = vad.is_speech_detected()
                        self._speech_active = is_speech

                        if is_speech and not was_speech:
                            self.bus.publish("vad", {"state": "start"})
                        elif not is_speech and was_speech:
                            self.bus.publish("vad", {"state": "end"})
                        was_speech = is_speech

                        # Instant Headset Barge-In: 4 consecutive VAD speech frames (~128ms) above noise floor cut off TTS
                        frame_rms = float(np.sqrt(np.mean(frame * frame))) if len(frame) else 0.0
                        cur_floor = float(self.get_config().get("rms_floor", 0.042))
                        if is_speech and frame_rms >= cur_floor * 0.75:
                            barge_frames += 1
                            if (
                                barge_frames >= max(1, int(self.get_config().get("barge_in_frames", 4) or 4))
                                and self.player.speaking
                                and self.get_config().get("barge_in", True)
                            ):
                                self.player.stop(reason="barge_in")
                        else:
                            barge_frames = 0

                        while not vad.empty():
                            seg = np.asarray(vad.front.samples, dtype=np.float32)
                            vad.pop()
                            try:
                                self._seg_queue.put_nowait(seg)
                            except queue.Full:
                                log("[mic] segment queue full, dropping oldest")
            except Exception as e:
                self._last_error = str(e)
                log(f"[mic] capture error: {e}")
                self.bus.publish("mic_error", {"error": str(e)})
            finally:
                self._speech_active = False
                with self._lock:
                    self._running = False
                try:
                    self._seg_queue.put_nowait(None)
                except queue.Full:
                    pass
                self.bus.publish("mic_state", {"running": False})
                log("[mic] listening stopped")

        with self._lock:
            self._running = True
            self._decode_thread = threading.Thread(target=_decode_worker, name="mic-decode", daemon=True)
            self._capture_thread = threading.Thread(target=_capture_worker, name="mic-capture", daemon=True)
            self._decode_thread.start()
            self._capture_thread.start()

        return {"ok": True, "running": True, "input_device": in_dev}

    def stop(self) -> dict[str, Any]:
        with self._lock:
            if not self._running:
                return {"ok": True, "running": False}
            self._stop_event.set()
            t_cap = self._capture_thread
            t_dec = self._decode_thread
        if t_cap and t_cap.is_alive():
            t_cap.join(timeout=2.0)
        if t_dec and t_dec.is_alive():
            t_dec.join(timeout=2.0)
        return {"ok": True, "running": False}


# ---------------------------------------------------------------------------
# Screen Capture & Low-Cost Local Companion Ring Buffer
# ---------------------------------------------------------------------------


class ScreenWatcher:
    IMAGE_PATCH = 14
    IMAGE_DOWNSAMPLE = 3
    IMAGE_CELL = IMAGE_PATCH * IMAGE_DOWNSAMPLE  # 42px
    IMAGE_TOKEN_CAP = 1024
    IMAGE_UPSCALE_AREA = 544 * 544
    SPEECH_TAIL_GUARD_SEC = 3.0
    BLACK_LUMA_THRESHOLD = 8.0

    def __init__(self, bus: EventBus, chat: ChatStore, get_config, player=None, on_config_changed=None) -> None:
        self.bus = bus
        self.chat = chat
        self.get_config = get_config
        self.player = player
        self.on_config_changed = on_config_changed
        self._lock = threading.Lock()
        self._running = False
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._ring: deque[dict[str, Any]] = deque(maxlen=60)
        self._last_thumb: np.ndarray | None = None
        self._last_notify_ts = 0.0
        self._last_keepalive_ts = 0.0
        self._last_diff = 0.0
        self._last_frame_ts = 0
        self._total_wakes = 0
        self._unacked_wakes = 0
        self._last_seen_user_seq = 0
        self._paused_reason = ""
        self._frame_ok: bool | None = None
        self._frame_error: str = ""
        self._frame_checked_at: int = 0
        FRAMES_DIR.mkdir(parents=True, exist_ok=True)

    @classmethod
    def estimate_tokens(cls, width: int, height: int) -> int:
        """精确估算视觉模型图片 token 消耗（对齐 see-now 42px 网格 + 544x544 下限 + 1024 不动点投影）。"""
        w = max(1.0, float(width))
        h = max(1.0, float(height))
        area = w * h
        if area < cls.IMAGE_UPSCALE_AREA:
            s = math.sqrt(cls.IMAGE_UPSCALE_AREA / area)
            w *= s
            h *= s
        max_pixels = cls.IMAGE_TOKEN_CAP * cls.IMAGE_CELL * cls.IMAGE_CELL
        if w * h > max_pixels:
            s = math.sqrt(max_pixels / (w * h))
            w *= s
            h *= s

        def _grid_tokens(cw: float, ch: float) -> int:
            cols = max(1, math.ceil(cw / cls.IMAGE_CELL))
            rows = max(1, math.ceil(ch / cls.IMAGE_CELL))
            return rows * (cols + 1) + 2

        toks = _grid_tokens(w, h)
        # 不动点投影：保证在 ceil 网格与换行符计数下不超过 IMAGE_TOKEN_CAP
        for _ in range(4):
            if toks <= cls.IMAGE_TOKEN_CAP:
                break
            s = math.sqrt((cls.IMAGE_TOKEN_CAP - 2) / float(max(1, toks - 2))) * 0.985
            w = max(1.0, w * s)
            h = max(1.0, h * s)
            toks = _grid_tokens(w, h)
        return toks

    def reset_wakes(self, reset_total: bool = False) -> None:
        with self._lock:
            self._unacked_wakes = 0
            self._paused_reason = ""
            self._last_seen_user_seq = self._latest_user_msg_seq()
            if reset_total:
                self._total_wakes = 0

    def _latest_user_msg_seq(self) -> int:
        try:
            hist = self.chat.history(limit=20)
            msgs = hist.get("messages") if isinstance(hist, dict) else []
            for m in reversed(msgs or []):
                if m.get("role") == "user":
                    return int(m.get("seq", 0) or 0)
        except Exception:
            pass
        return self._last_seen_user_seq

    @staticmethod
    def normalize_watch_region(raw: Any) -> list[float] | None:
        """校验并规范化归一化选区 [rx, ry, rw, rh]（0.0~1.0）。无效或全屏时返回 None。"""
        if raw is None:
            return None
        if isinstance(raw, dict):
            if raw.get("clear"):
                return None
            if "region" in raw:
                return ScreenWatcher.normalize_watch_region(raw.get("region"))
            vals = [raw.get("x"), raw.get("y"), raw.get("w"), raw.get("h")]
        elif isinstance(raw, (list, tuple)) and len(raw) == 4:
            vals = list(raw)
        else:
            return None
        try:
            rx, ry, rw, rh = [float(v) for v in vals]
        except (TypeError, ValueError):
            return None
        if rw <= 0.02 or rh <= 0.02:
            return None
        rx = max(0.0, min(0.98, rx))
        ry = max(0.0, min(0.98, ry))
        rw = max(0.02, min(1.0 - rx, rw))
        rh = max(0.02, min(1.0 - ry, rh))
        if rx <= 0.005 and ry <= 0.005 and rw >= 0.99 and rh >= 0.99:
            return None
        return [round(rx, 4), round(ry, 4), round(rw, 4), round(rh, 4)]

    def get_meta(self) -> dict[str, Any]:
        cfg = self.get_config()
        with self._lock:
            ring_cnt = len(self._ring)
            ring_cap = self._ring.maxlen or 60
            if ring_cnt >= 2:
                span_cov = max(0.0, (self._ring[-1]["ts"] - self._ring[0]["ts"]) / 1000.0)
            else:
                span_cov = 0.0
            last_diff = round(self._last_diff, 4)
            last_ts = self._last_frame_ts
            total_w = self._total_wakes
            unacked_w = self._unacked_wakes
            paused_r = self._paused_reason
            running = self._running
        fw = int(cfg.get("frame_default_width", 798) or 798)
        fh = max(180, int(round(fw * 9 / 16)))
        return {
            "ok": True,
            "watch_running": running,
            "active_notify": bool(cfg.get("watch_active_notify", False)),
            "pace": str(cfg.get("watch_pace", "normal") or "normal"),
            "paces": {k: {"label": v["label"], **{pk: pv for pk, pv in v.items() if pk != "label"}} for k, v in WATCH_PACES.items()},
            "ring_count": ring_cnt,
            "ring_capacity": ring_cap,
            "span_covered_sec": round(span_cov, 1),
            "last_diff": last_diff,
            "last_frame_ts": last_ts,
            "total_wakes": total_w,
            "max_wakes": int(cfg.get("watch_max_wakes", 30) or 30),
            "unacked_wakes": unacked_w,
            "max_unacked": int(cfg.get("watch_max_unacked", 3) or 3),
            "paused_reason": paused_r,
            "watch_region": self.normalize_watch_region(cfg.get("watch_region")),
            "token_est_single": self.estimate_tokens(fw, fh),
            "token_est_grid": self.estimate_tokens(798, 462),
        }

    @property
    def frame_ok(self) -> bool | None:
        return self._frame_ok

    @property
    def frame_error(self) -> str:
        return self._frame_error

    def probe_frame(self) -> bool:
        try:
            self._capture_pil(monitor=1, max_width=320)
            return True
        except Exception:
            return False

    @property
    def running(self) -> bool:
        return self._running

    def _cleanup_old_frames(self, keep: int = 30) -> None:
        try:
            files = sorted(
                (p for p in FRAMES_DIR.glob("frame-*.jpg")),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            for old in files[keep:]:
                old.unlink(missing_ok=True)
        except Exception:
            pass

    def _capture_via_ffmpeg(self, engine: str, max_width: int = 1280) -> Image.Image:
        if not FFMPEG_EXE.exists():
            raise FileNotFoundError(f"ffmpeg not found at {FFMPEG_EXE}")
        scale = f"scale='min({max_width},iw)':-2" if max_width > 0 else "null"
        if engine == "ddagrab":
            cmd = [
                str(FFMPEG_EXE),
                "-hide_banner",
                "-loglevel",
                "error",
                "-filter_complex",
                f"ddagrab=framerate=1:draw_mouse=1,hwdownload,format=bgra,{scale}",
                "-frames:v",
                "1",
                "-f",
                "image2pipe",
                "-vcodec",
                "mjpeg",
                "pipe:1",
            ]
        else:
            cmd = [
                str(FFMPEG_EXE),
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "gdigrab",
                "-framerate",
                "1",
                "-i",
                "desktop",
                "-vf",
                scale,
                "-frames:v",
                "1",
                "-f",
                "image2pipe",
                "-vcodec",
                "mjpeg",
                "pipe:1",
            ]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(cmd, capture_output=True, timeout=6.0, creationflags=creationflags)
        if proc.returncode != 0 or not proc.stdout:
            err = proc.stderr.decode("utf-8", errors="ignore").strip()[:240]
            raise RuntimeError(f"ffmpeg {engine} failed: {err or f'exit {proc.returncode}'}")
        return Image.open(io.BytesIO(proc.stdout)).convert("RGB")

    def _capture_pil(self, monitor: int = 1, max_width: int = 1280) -> Image.Image:
        errors: list[str] = []
        # 1. Try mss (fastest, ~15ms)
        try:
            mss_cls = getattr(mss, "MSS", mss.mss)
            with mss_cls() as sct:
                idx = monitor if 0 <= monitor < len(sct.monitors) else 1
                raw = sct.grab(sct.monitors[idx])
                img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
            if max_width > 0 and img.width > max_width:
                ratio = max_width / float(img.width)
                img = img.resize((max_width, max(1, int(img.height * ratio))), Image.Resampling.LANCZOS)
            self._frame_ok = True
            self._frame_error = ""
            self._frame_checked_at = int(time.time() * 1000)
            return img
        except Exception as e:
            errors.append(f"mss: {e}")

        # 2. Try ffmpeg ddagrab (DXGI Desktop Duplication)
        try:
            img = self._capture_via_ffmpeg("ddagrab", max_width=max_width)
            self._frame_ok = True
            self._frame_error = ""
            self._frame_checked_at = int(time.time() * 1000)
            return img
        except Exception as e:
            errors.append(str(e))

        # 3. Try ffmpeg gdigrab
        try:
            img = self._capture_via_ffmpeg("gdigrab", max_width=max_width)
            self._frame_ok = True
            self._frame_error = ""
            self._frame_checked_at = int(time.time() * 1000)
            return img
        except Exception as e:
            errors.append(str(e))

        err_msg = (
            "Screen capture blocked or unavailable (check if screen is locked, UAC prompt is active, "
            "or gateway was started outside the interactive desktop). Details: " + " | ".join(errors)
        )
        self._frame_ok = False
        self._frame_error = err_msg[:300]
        self._frame_checked_at = int(time.time() * 1000)
        raise RuntimeError(err_msg)

    def _thumb(self, img: Image.Image) -> np.ndarray:
        small = img.convert("L").resize((96, 54), Image.Resampling.BILINEAR)
        return np.asarray(small, dtype=np.float32) / 255.0

    def _diff(self, a: np.ndarray | None, b: np.ndarray) -> float:
        if a is None or a.shape != b.shape:
            return 1.0
        return float(np.mean(np.abs(a - b)))

    def _normalize_dark(self, img: Image.Image) -> Image.Image:
        """暗场轻度提亮（晚上看电影/暗色游戏不至于黑成一片）。"""
        arr = np.asarray(img, dtype=np.float32)
        mean_luma = float(arr.mean())
        if mean_luma < 36.0:
            gamma = 0.68
            boosted = np.clip(((arr / 255.0) ** gamma) * 255.0, 0, 255).astype(np.uint8)
            return Image.fromarray(boosted, mode="RGB")
        return img

    def _load_stamp_font(self, size: int = 13):
        if hasattr(self, "_cached_font") and self._cached_font is not None:
            return self._cached_font
        for path in (
            r"C:\Windows\Fonts\consolab.ttf",
            r"C:\Windows\Fonts\consola.ttf",
            r"C:\Windows\Fonts\segoeuib.ttf",
            r"C:\Windows\Fonts\arialbd.ttf",
            r"C:\Windows\Fonts\arial.ttf",
        ):
            if os.path.exists(path):
                try:
                    self._cached_font = ImageFont.truetype(path, size)
                    return self._cached_font
                except Exception:
                    pass
        self._cached_font = ImageFont.load_default()
        return self._cached_font

    def _stamp_tile(self, tile: Image.Image, label: str, highlight: bool = False) -> Image.Image:
        out = tile.copy()
        draw = ImageDraw.Draw(out, "RGBA")
        font = self._load_stamp_font(13)
        text = f"★ {label}" if highlight else label
        bbox = draw.textbbox((0, 0), text, font=font)
        tw = max(48, bbox[2] - bbox[0])
        th = max(14, bbox[3] - bbox[1])
        pad_x, pad_y = 6, 3
        bg_fill = (180, 95, 6, 225) if highlight else (0, 0, 0, 205)
        draw.rectangle([(3, 3), (3 + tw + pad_x * 2, 3 + th + pad_y * 2)], fill=bg_fill)
        draw.text((3 + pad_x, 3 + pad_y - 1), text, font=font, fill=(255, 255, 255, 255))
        if highlight:
            w_im, h_im = out.size
            for b in range(3):
                draw.rectangle([(b, b), (w_im - 1 - b, h_im - 1 - b)], outline=(245, 158, 11, 240))
        return out

    def _crop_region(
        self,
        img: Image.Image,
        region: tuple[float, float, float, float] | list[float] | None,
        full_size: tuple[int, int] | None = None,
    ) -> Image.Image:
        if not region or len(region) != 4:
            return img
        rx, ry, rw, rh = [float(v) for v in region]
        # 归一化坐标 (0.0~1.0)
        is_norm = (0.0 <= rx <= 1.0 and 0.0 <= ry <= 1.0 and 0.0 < rw <= 1.0 and 0.0 < rh <= 1.0 and (rw <= 1.0 and rh <= 1.0) and not (rw > 1.0 or rh > 1.0 or rx > 1.0 or ry > 1.0))
        # 严格区分像素 (例如 100,200,800,600) 与归一化 (例如 0.1,0.2,0.5,0.5)
        if is_norm and (rx < 1.0 and ry < 1.0 and (rw < 1.0 or rh < 1.0 or (rx > 0.0 or ry > 0.0))):
            x1 = int(round(rx * img.width))
            y1 = int(round(ry * img.height))
            x2 = int(round((rx + rw) * img.width))
            y2 = int(round((ry + rh) * img.height))
        else:
            irx, iry, irw, irh = int(rx), int(ry), int(rw), int(rh)
            if full_size and full_size[0] > 0 and full_size[1] > 0 and full_size != img.size:
                sx = img.width / float(full_size[0])
                sy = img.height / float(full_size[1])
                irx, iry, irw, irh = int(irx * sx), int(iry * sy), int(irw * sx), int(irh * sy)
            x1 = irx
            y1 = iry
            x2 = irx + max(1, irw)
            y2 = iry + max(1, irh)
        x1 = max(0, min(img.width - 1, x1))
        y1 = max(0, min(img.height - 1, y1))
        x2 = max(x1 + 1, min(img.width, x2))
        y2 = max(y1 + 1, min(img.height, y2))
        return img.crop((x1, y1, x2, y2))

    @staticmethod
    def _select_span_frames(
        ring_copy: list[dict[str, Any]],
        n_hist: int,
        span_sec: float,
        now_ms: int,
    ) -> list[dict[str, Any]]:
        """时间跨度 + 变化量加权选帧：0.5*novelty + 0.3*recency + 0.2*spread，带最小时间间隔保护。"""
        if not ring_copy or n_hist <= 0:
            return []
        eff_span = max(5.0, float(span_sec)) if span_sec and span_sec > 0 else 180.0
        cutoff_ms = now_ms - int(eff_span * 1000.0)
        cands = [item for item in ring_copy if item["ts"] >= cutoff_ms]
        if not cands:
            cands = list(ring_copy)
        if len(cands) <= n_hist:
            return sorted(cands, key=lambda x: x["ts"])

        # 归一化 novelty（排除首帧 diff=1.0 失真：仅在多帧存在时平滑）
        raw_diffs = [max(0.0, float(c.get("diff", 0.0))) for c in cands]
        max_diff = max(raw_diffs) if raw_diffs else 1.0
        if max_diff <= 1e-6:
            max_diff = 1.0
        tau_ms = max(1000.0, (eff_span * 1000.0) / 3.0)
        min_gap_ms = (eff_span * 1000.0 / float(max(1, n_hist))) * 0.45

        chosen: list[dict[str, Any]] = []
        chosen_ids: set[int] = set()

        # 1) 保底选入变化量最大的关键事件帧
        peak_idx = max(range(len(cands)), key=lambda i: raw_diffs[i])
        chosen.append(cands[peak_idx])
        chosen_ids.add(peak_idx)

        # 2) 贪心迭代选足 n_hist 帧
        while len(chosen) < n_hist:
            best_i = -1
            best_score = -1.0
            for pass_relax in (False, True):
                for i, c in enumerate(cands):
                    if i in chosen_ids:
                        continue
                    age_ms = max(0.0, float(now_ms - c["ts"]))
                    min_dist = min(abs(c["ts"] - ch["ts"]) for ch in chosen)
                    if not pass_relax and min_dist < min_gap_ms and raw_diffs[i] < 0.18:
                        continue
                    novelty = raw_diffs[i] / max_diff
                    recency = math.exp(-age_ms / tau_ms)
                    spread = min(1.0, min_dist / max(1.0, eff_span * 1000.0 / float(max(1, n_hist))))
                    score = 0.5 * novelty + 0.3 * recency + 0.2 * spread
                    if score > best_score:
                        best_score = score
                        best_i = i
                if best_i >= 0:
                    break
            if best_i < 0:
                break
            chosen.append(cands[best_i])
            chosen_ids.add(best_i)

        return sorted(chosen, key=lambda x: x["ts"])

    def _grid_rects(self, count: int, cw: int, ch: int) -> list[tuple[int, int, int, int]]:
        """零黑块自适应网格：任意 1..6 帧都 100% 铺满画布，奇数帧让最新实时帧跨两列放大。"""
        if count <= 1:
            return [(0, 0, cw, ch)]
        if count == 2:
            h1 = ch // 2
            return [(0, 0, cw, h1), (0, h1, cw, ch - h1)]
        if count == 3:
            w1, h1 = cw // 2, ch // 2
            return [(0, 0, w1, h1), (w1, 0, cw - w1, h1), (0, h1, cw, ch - h1)]
        if count == 4:
            w1, h1 = cw // 2, ch // 2
            return [
                (0, 0, w1, h1),
                (w1, 0, cw - w1, h1),
                (0, h1, w1, ch - h1),
                (w1, h1, cw - w1, ch - h1),
            ]
        if count == 5:
            w1, h1 = cw // 2, ch // 3
            return [
                (0, 0, w1, h1),
                (w1, 0, cw - w1, h1),
                (0, h1, w1, h1),
                (w1, h1, cw - w1, h1),
                (0, h1 * 2, cw, ch - h1 * 2),
            ]
        w1, h1 = cw // 2, ch // 3
        return [
            (0, 0, w1, h1),
            (w1, 0, cw - w1, h1),
            (0, h1, w1, h1),
            (w1, h1, cw - w1, h1),
            (0, h1 * 2, w1, ch - h1 * 2),
            (w1, h1 * 2, cw - w1, ch - h1 * 2),
        ]

    def grab_frame(
        self,
        monitor: int = 1,
        max_width: int = 1280,
        quality: int = 75,
        strip: bool = False,
        pack: str = "single",
        frames: int = 6,
        cols: int = 2,
        w: int = 798,
        h: int = 462,
        region: tuple[float, float, float, float] | list[float] | None = None,
        include_base64: bool = False,
        span: float = 0.0,
        stamp: bool = True,
        highlight: bool = False,
        use_region: bool = False,
        max_bytes: int = 0,
        adaptive: bool = True,
    ) -> dict[str, Any]:
        ts = int(time.time() * 1000)
        cfg = self.get_config()
        eff_region: tuple[float, float, float, float] | list[float] | None = region
        if eff_region is None and use_region:
            eff_region = self.normalize_watch_region(cfg.get("watch_region"))

        frame_meta: list[dict[str, Any]] = []
        ring_count_snap = 0
        adaptive_reduced = False

        if pack == "grid":
            n_frames = max(1, min(6, int(frames)))
            canvas_w = max(320, min(1600, int(w)))
            canvas_h = max(180, min(1200, int(h)))

            with self._lock:
                ring_count_snap = len(self._ring)
                ring_copy = [
                    {
                        "ts": item["ts"],
                        "img": item["img"].copy(),
                        "diff": float(item.get("diff", 0.0)),
                        "is_bootstrap": bool(item.get("is_bootstrap", False)),
                    }
                    for item in self._ring
                ]
            raw_fresh = self._capture_pil(monitor=monitor, max_width=0 if eff_region else max(canvas_w, 798))
            full_size = raw_fresh.size if eff_region else None
            fresh_img = self._crop_region(raw_fresh, eff_region) if eff_region else raw_fresh
            fresh_item = {"ts": ts, "img": fresh_img, "diff": 1.0, "is_live": True}

            if ring_copy and n_frames > 1:
                eff_span = float(span) if span and span > 0 else 180.0
                hist_items = self._select_span_frames(ring_copy, n_frames - 1, eff_span, ts)
                # 静态自适应降帧：排除启动首帧 bootstrap，当真实历史最大 Δ < 0.20 时自动减少重复格数
                if adaptive and len(hist_items) > 1:
                    real_diffs = [
                        float(h.get("diff", 0.0))
                        for h in hist_items
                        if not h.get("is_bootstrap") and float(h.get("diff", 0.0)) < 0.999
                    ]
                    max_hist_diff = max(real_diffs) if real_diffs else 0.0
                    if max_hist_diff < 0.03:
                        hist_items = []
                        adaptive_reduced = True
                    elif max_hist_diff < 0.20:
                        real_cands = [h for h in hist_items if not h.get("is_bootstrap")] or hist_items
                        peak_one = max(real_cands, key=lambda x: float(x.get("diff", 0.0)))
                        hist_items = [peak_one]
                        adaptive_reduced = True
                if eff_region:
                    for hi in hist_items:
                        hi["img"] = self._crop_region(hi["img"], eff_region, full_size=full_size)
                selected = hist_items + [fresh_item]
            else:
                selected = [fresh_item]

            # 少帧降尺寸：1~2 帧时不浪费 798x462 大画布
            if len(selected) == 1 and canvas_w > 672:
                canvas_w = 672
                canvas_h = min(canvas_h, 378)
            elif len(selected) == 2 and canvas_w > 756:
                canvas_w = 756
                canvas_h = min(canvas_h, 420)

            peak_hist_idx = -1
            if highlight and len(selected) > 1:
                hist_only = selected[:-1]
                peak_hist_idx = max(range(len(hist_only)), key=lambda i: float(hist_only[i].get("diff", 0.0)))

            rects = self._grid_rects(len(selected), canvas_w, canvas_h)
            canvas = Image.new("RGB", (canvas_w, canvas_h), (12, 14, 18))
            for idx_sel, (item, (rx, ry, rw, rh)) in enumerate(zip(selected, rects)):
                im = self._normalize_dark(item["img"])
                im = im.resize((rw, rh), Image.Resampling.LANCZOS)
                t_str = time.strftime("%H:%M:%S", time.localtime(item["ts"] / 1000.0))
                is_peak = idx_sel == peak_hist_idx
                if stamp:
                    im = self._stamp_tile(im, t_str, highlight=is_peak)
                elif is_peak:
                    draw_hl = ImageDraw.Draw(im, "RGBA")
                    for b in range(3):
                        draw_hl.rectangle([(b, b), (rw - 1 - b, rh - 1 - b)], outline=(245, 158, 11, 240))
                canvas.paste(im, (rx, ry))
                frame_meta.append(
                    {
                        "ts": item["ts"],
                        "time": t_str,
                        "diff": round(float(item.get("diff", 0.0)), 4),
                        "rect": [rx, ry, rw, rh],
                        "highlight": is_peak,
                        "live": bool(item.get("is_live", False)),
                    }
                )
            img = canvas
        elif strip:
            with self._lock:
                ring_count_snap = len(self._ring)
                recent_imgs = [item["img"].copy() for item in list(self._ring)[-3:]]
            fresh = self._capture_pil(monitor=monitor, max_width=640)
            if eff_region:
                fresh = self._crop_region(fresh, eff_region)
                recent_imgs = [self._crop_region(im, eff_region) for im in recent_imgs]
            if not recent_imgs:
                imgs = [fresh]
            else:
                imgs = [im.resize((420, max(1, int(im.height * 420 / im.width))), Image.Resampling.LANCZOS) for im in recent_imgs]
                fresh_s = fresh.resize((420, max(1, int(fresh.height * 420 / fresh.width))), Image.Resampling.LANCZOS)
                imgs = imgs[-2:] + [fresh_s]
            hh = max(im.height for im in imgs)
            ww = sum(im.width for im in imgs)
            canvas = Image.new("RGB", (ww, hh), (0, 0, 0))
            x = 0
            for im in imgs:
                canvas.paste(im, (x, 0))
                x += im.width
            img = canvas
        else:
            with self._lock:
                ring_count_snap = len(self._ring)
            if eff_region:
                raw_img = self._capture_pil(monitor=monitor, max_width=0)
                img = self._crop_region(raw_img, eff_region)
                if max_width > 0 and img.width > max_width:
                    ratio = max_width / float(img.width)
                    img = img.resize((max_width, max(1, int(img.height * ratio))), Image.Resampling.LANCZOS)
                img = self._normalize_dark(img)
            else:
                img = self._normalize_dark(self._capture_pil(monitor=monitor, max_width=max_width))

        eff_q = max(35, min(95, int(quality)))
        jpeg_bytes = b""
        while True:
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=eff_q, optimize=True)
            jpeg_bytes = buf.getvalue()
            if max_bytes <= 0 or len(jpeg_bytes) <= max_bytes or eff_q <= 35:
                break
            eff_q = max(35, eff_q - 10)

        fname = f"frame-{ts}.jpg"
        fpath = FRAMES_DIR / fname
        fpath.write_bytes(jpeg_bytes)
        latest_path = FRAMES_DIR / "latest.jpg"
        try:
            latest_path.write_bytes(jpeg_bytes)
        except Exception:
            pass
        self._cleanup_old_frames()

        token_est = self.estimate_tokens(img.width, img.height)

        out: dict[str, Any] = {
            "ok": True,
            "path": str(fpath),
            "latest_path": str(latest_path),
            "width": img.width,
            "height": img.height,
            "bytes": len(jpeg_bytes),
            "quality_used": eff_q,
            "token_est": token_est,
            "ts": ts,
            "pack": pack,
            "strip": strip,
            "ring_count": ring_count_snap,
            "region_applied": list(eff_region) if eff_region else None,
            "adaptive_reduced": adaptive_reduced,
        }
        if span and span > 0:
            out["span_sec"] = float(span)
        if frame_meta:
            out["frames"] = frame_meta
        if include_base64:
            out["base64"] = base64.b64encode(jpeg_bytes).decode("ascii")
            out["mime_type"] = "image/jpeg"
        return out

    def start(self, active_notify: bool | None = None) -> dict[str, Any]:
        with self._lock:
            if active_notify is not None:
                self.get_config()["watch_active_notify"] = bool(active_notify)
                if active_notify:
                    self._unacked_wakes = 0
                    self._paused_reason = ""
                    self._last_seen_user_seq = self._latest_user_msg_seq()
            if self._running:
                return {
                    "ok": True,
                    "running": True,
                    "active_notify": self.get_config().get("watch_active_notify", False),
                    "meta": self.get_meta(),
                }
            self._stop_event.clear()
            self._running = True
            self._total_wakes = 0
            self._unacked_wakes = 0
            self._paused_reason = ""
            self._last_seen_user_seq = self._latest_user_msg_seq()

            def _loop() -> None:
                log("[watch] background ring watcher started")
                self.bus.publish(
                    "watch_state",
                    {
                        "running": True,
                        "active_notify": self.get_config().get("watch_active_notify", False),
                        "paused_reason": "",
                    },
                )
                try:
                    while not self._stop_event.is_set():
                        cfg = self.get_config()
                        interval = max(0.5, float(cfg.get("watch_interval_sec", 2.0) or 2.0))
                        threshold = float(cfg.get("watch_threshold", 0.075) or 0.075)
                        cooldown = float(cfg.get("watch_cooldown_sec", 20.0) or 20.0)
                        keepalive = max(3.0, float(cfg.get("watch_keepalive_sec", 15.0) or 15.0))
                        max_wakes = max(1, int(cfg.get("watch_max_wakes", 30) or 30))
                        max_unacked = max(1, int(cfg.get("watch_max_unacked", 3) or 3))
                        notify = bool(cfg.get("watch_active_notify", False))
                        saved_region = self.normalize_watch_region(cfg.get("watch_region"))

                        try:
                            img = self._capture_pil(monitor=1, max_width=960)
                            # 若用户设定了固定观察选区，diff 检测也聚焦该选区
                            diff_img = self._crop_region(img, saved_region) if saved_region else img
                            th = self._thumb(diff_img)
                            mean_luma = float(th.mean()) * 255.0
                            if mean_luma < self.BLACK_LUMA_THRESHOLD:
                                self._stop_event.wait(timeout=interval)
                                continue

                            is_bootstrap = self._last_thumb is None
                            diff = 0.0 if is_bootstrap else self._diff(self._last_thumb, th)
                            self._last_thumb = th
                            now_mono = time.monotonic()
                            now_ms = int(time.time() * 1000)

                            need_keepalive = (now_mono - self._last_keepalive_ts) >= keepalive
                            with self._lock:
                                self._last_diff = diff
                                if is_bootstrap or diff >= threshold * 0.5 or not self._ring or need_keepalive:
                                    self._ring.append(
                                        {"ts": now_ms, "img": img, "diff": diff, "is_bootstrap": is_bootstrap}
                                    )
                                    self._last_frame_ts = now_ms
                                    if is_bootstrap or need_keepalive or not self._ring:
                                        self._last_keepalive_ts = now_mono

                            # 用户若有新消息发出，视为已回应，清零未回应计数
                            cur_user_seq = self._latest_user_msg_seq()
                            if cur_user_seq > self._last_seen_user_seq:
                                with self._lock:
                                    self._last_seen_user_seq = cur_user_seq
                                    self._unacked_wakes = 0

                            if notify and diff >= threshold and (now_mono - self._last_notify_ts) >= cooldown:
                                # 止损阀 1：播音礼让（正在播音或播音刚结束 < 3s 不打扰）
                                speaking_now = bool(self.player and self.player.speaking)
                                recent_tts = bool(
                                    self.player
                                    and self.player.last_play_end_ts > 0
                                    and (now_mono - self.player.last_play_end_ts) < self.SPEECH_TAIL_GUARD_SEC
                                )
                                if speaking_now or recent_tts:
                                    self._stop_event.wait(timeout=interval)
                                    continue

                                # 止损阀 2 & 3：未回应熔断 / 会话上限
                                pause_reason = ""
                                with self._lock:
                                    if self._unacked_wakes >= max_unacked:
                                        pause_reason = "unacked_limit"
                                    elif self._total_wakes >= max_wakes:
                                        pause_reason = "max_wakes"
                                if pause_reason:
                                    cfg["watch_active_notify"] = False
                                    with self._lock:
                                        self._paused_reason = pause_reason
                                    if self.on_config_changed:
                                        try:
                                            self.on_config_changed()
                                        except Exception:
                                            pass
                                    log(f"[watch] active_notify auto-paused reason={pause_reason} total={self._total_wakes} unacked={self._unacked_wakes}")
                                    self.bus.publish(
                                        "watch_state",
                                        {
                                            "running": True,
                                            "active_notify": False,
                                            "paused_reason": pause_reason,
                                            "total_wakes": self._total_wakes,
                                            "unacked_wakes": self._unacked_wakes,
                                        },
                                    )
                                    self.bus.publish("config", {"config": cfg})
                                    self._stop_event.wait(timeout=interval)
                                    continue

                                self._last_notify_ts = now_mono
                                with self._lock:
                                    self._total_wakes += 1
                                    self._unacked_wakes += 1
                                saved = self.grab_frame(monitor=1, max_width=1280, quality=72, strip=False)
                                log(
                                    f"[watch] screen changed diff={diff:.3f} wakes={self._total_wakes}/{max_wakes} "
                                    f"unacked={self._unacked_wakes}/{max_unacked} path={saved['path']}"
                                )
                                sc_info = {
                                    "path": saved["path"],
                                    "latest_path": saved["latest_path"],
                                    "diff": round(diff, 4),
                                    "target": cfg.get("active_target", "antigravity"),
                                    "ts": now_ms,
                                    "total_wakes": self._total_wakes,
                                    "unacked_wakes": self._unacked_wakes,
                                }
                                self.chat.notify_screen_changed(sc_info)
                                self.bus.publish("screen_changed", sc_info)
                        except Exception as e:
                            log(f"[watch] loop error: {e}")

                        self._stop_event.wait(timeout=interval)
                finally:
                    with self._lock:
                        self._running = False
                    self.bus.publish("watch_state", {"running": False})
                    log("[watch] background ring watcher stopped")

            self._thread = threading.Thread(target=_loop, name="screen-watcher", daemon=True)
            self._thread.start()

        return {
            "ok": True,
            "running": True,
            "active_notify": self.get_config().get("watch_active_notify", False),
            "meta": self.get_meta(),
        }

    def stop(self) -> dict[str, Any]:
        with self._lock:
            if not self._running:
                return {"ok": True, "running": False}
            self._stop_event.set()
            t = self._thread
        if t and t.is_alive():
            t.join(timeout=2.0)
        return {"ok": True, "running": False}


# ---------------------------------------------------------------------------
# Floating Web Window Controller (Edge App + Win32 Topmost & Opacity)
# ---------------------------------------------------------------------------


class FloatingWindowController:
    TITLE_TOKEN = "SpeakDock ·"

    def __init__(self, port: int) -> None:
        self.port = port
        self._lock = threading.Lock()
        self._topmost = True
        self._opacity = 0.92

    def _find_edge_exe(self) -> str | None:
        candidates = [
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        ]
        for c in candidates:
            if os.path.exists(c):
                return c
        return None

    def _find_hwnds(self) -> list[int]:
        if os.name != "nt":
            return []
        import ctypes

        user32 = ctypes.windll.user32
        found: list[int] = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def _enum_cb(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length > 0:
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                if self.TITLE_TOKEN in buf.value:
                    found.append(int(hwnd))
            return True

        user32.EnumWindows(_enum_cb, 0)
        return found

    def apply_style(self, topmost: bool | None = None, opacity: float | None = None) -> dict[str, Any]:
        with self._lock:
            if topmost is not None:
                self._topmost = bool(topmost)
            if opacity is not None:
                self._opacity = max(0.35, min(1.0, float(opacity)))
            t_val = self._topmost
            o_val = self._opacity

        if os.name != "nt":
            return {"ok": True, "applied": 0, "topmost": t_val, "opacity": o_val}

        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetWindowLongW.restype = ctypes.c_long
        user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
        user32.SetWindowLongW.restype = ctypes.c_long
        user32.SetLayeredWindowAttributes.argtypes = [wintypes.HWND, wintypes.DWORD, wintypes.BYTE, wintypes.DWORD]
        user32.SetLayeredWindowAttributes.restype = wintypes.BOOL
        user32.SetWindowPos.argtypes = [
            wintypes.HWND,
            wintypes.HWND,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
        ]
        user32.SetWindowPos.restype = wintypes.BOOL

        hwnds = self._find_hwnds()
        GWL_EXSTYLE = -20
        WS_EX_LAYERED = 0x00080000
        LWA_ALPHA = 0x00000002
        HWND_TOPMOST = ctypes.c_void_p(-1)
        HWND_NOTOPMOST = ctypes.c_void_p(-2)
        SWP_NOMOVE = 0x0002
        SWP_NOSIZE = 0x0001
        SWP_NOACTIVATE = 0x0010

        alpha_byte = int(round(o_val * 255))
        for hwnd in hwnds:
            try:
                h_ptr = ctypes.c_void_p(hwnd)
                ex_style = user32.GetWindowLongW(h_ptr, GWL_EXSTYLE)
                if not (ex_style & WS_EX_LAYERED):
                    user32.SetWindowLongW(h_ptr, GWL_EXSTYLE, ex_style | WS_EX_LAYERED)
                user32.SetLayeredWindowAttributes(h_ptr, 0, alpha_byte, LWA_ALPHA)
                ok_pos = user32.SetWindowPos(
                    h_ptr,
                    HWND_TOPMOST if t_val else HWND_NOTOPMOST,
                    0,
                    0,
                    0,
                    0,
                    SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
                )
                if not ok_pos:
                    log(f"[win] SetWindowPos returned False hwnd={hwnd}")
            except Exception as e:
                log(f"[win] style err hwnd={hwnd}: {e}")

        return {"ok": True, "applied": len(hwnds), "topmost": t_val, "opacity": o_val}

    def open(self, width: int = 400, height: int = 720, topmost: bool = True, opacity: float = 0.92) -> dict[str, Any]:
        hwnds = self._find_hwnds()
        if hwnds:
            self.apply_style(topmost=topmost, opacity=opacity)
            return {"ok": True, "already_open": True, "hwnds": hwnds}

        exe = self._find_edge_exe()
        if not exe:
            return {"ok": False, "error": "No Edge or Chrome executable found"}

        UI_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        url = f"http://127.0.0.1:{self.port}/ui"
        cmd = [
            exe,
            f"--app={url}",
            f"--user-data-dir={UI_PROFILE_DIR}",
            f"--window-size={int(width)},{int(height)}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-features=TranslateUI",
        ]
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        def _post_style() -> None:
            for _ in range(25):
                time.sleep(0.25)
                if self._find_hwnds():
                    self.apply_style(topmost=topmost, opacity=opacity)
                    return

        threading.Thread(target=_post_style, name="win-style", daemon=True).start()
        return {"ok": True, "launched": True, "url": url, "topmost": topmost, "opacity": opacity}


# ---------------------------------------------------------------------------
# Gateway State & HTTP Server
# ---------------------------------------------------------------------------


class SenseGateway:
    def __init__(self) -> None:
        BASE_DIR.mkdir(parents=True, exist_ok=True)
        self.config: dict[str, Any] = dict(DEFAULT_CONFIG)
        self._load_config()
        try:
            apply_data_dir(self.config.get("data_dir", ""))
        except Exception as e:
            log(f"[storage] custom data_dir failed, fallback to default: {e}")
            apply_data_dir("")
        self.bus = EventBus()
        self.hosts = HostRegistry(self.bus)
        self.chat = ChatStore(self.bus)
        self.player = AudioPlayer(self.bus, self.chat, lambda: self.config)
        self.mic = MicListener(self.bus, self.chat, self.player, self.hosts, lambda: self.config)
        self.watcher = ScreenWatcher(self.bus, self.chat, lambda: self.config, player=self.player, on_config_changed=self.save_config)
        threading.Thread(target=self._auto_clean_loop, name="storage-cleaner", daemon=True).start()
        threading.Thread(target=self._watch_window_close_loop, name="win-close-watcher", daemon=True).start()
        self.window = FloatingWindowController(DEFAULT_PORT)
        self._last_auto_open_win_ts = 0.0
        self._last_sensory_ts = time.monotonic()
        self.started_at = int(time.time() * 1000)
        self.server: ThreadingHTTPServer | None = None

    def touch_sensory(self) -> None:
        self._last_sensory_ts = time.monotonic()

    def auto_focus_on_join(self, target: str) -> None:
        """新宿主上麦时，若当前选中的接收角色全部离线，自动将焦点切给刚上麦的宿主（解决纯 DSH/单宿主新用户听不到的问题）。"""
        t = str(target or "").strip()
        if not t or t in ("all", "client", "ui_test"):
            return
        raw_targets = self.config.get("active_targets")
        cur_targets = [str(x).strip() for x in raw_targets if str(x).strip()] if isinstance(raw_targets, list) else []
        if not cur_targets:
            fb = str(self.config.get("active_target", "") or "").strip()
            if fb:
                cur_targets = [fb]
        if t in cur_targets:
            self._maybe_play_onboarding(t)
            return
        grace = float(self.config.get("online_grace_sec", 180.0) or 180.0)
        waiters_map, online_list = self.chat.waiters_snapshot(grace_sec=grace)
        online_set = set(online_list) | set(waiters_map.keys())
        any_selected_online = any((cid in online_set) for cid in cur_targets)
        if not any_selected_online:
            self.config["active_target"] = t
            self.config["active_targets"] = [t]
            self.save_config()
            log(f"[route] auto-focused newly joined host target={t} (prev={cur_targets} offline)")
            self.bus.publish("focus_switched", {"target": t, "targets": [t], "by": "auto_join"})
            self.bus.publish("config", {"config": self.config})
        self._maybe_play_onboarding(t)

    def _maybe_play_onboarding(self, source: str) -> None:
        """全新安装首次有宿主上麦时，主动播放一次开箱语音引导（提醒开麦与更换音色位置）。"""
        if bool(self.config.get("onboarding_welcomed", False)):
            return
        # 若已有历史对话，视为老用户升级，不再打扰
        if self.chat.last_msg_seq > 0:
            self.config["onboarding_welcomed"] = True
            self.save_config()
            return
        self.config["onboarding_welcomed"] = True
        self.save_config()
        spoken = (
            "欢迎使用 SpeakDock！我现在已经在麦上等你啦。"
            "点一下浮窗左上方发光的开启麦克风按钮，就能直接跟我说话。"
            "如果想换声音、切离线语音或接入复刻音色，点右上角小齿轮设置里的语音就能一键调整。"
        )
        display = (
            "👋 欢迎使用 SpeakDock！我现在已经在麦上等你啦~\n"
            "1. 点浮窗左上方发光的「🎤 开启麦克风」就能直接开口说话；\n"
            "2. 想换音色、切纯本地离线模式或配置声音复刻，点右上角「⚙️ → 🎙️ 语音」即可一键切换！"
        )

        def _speak_bg() -> None:
            time.sleep(0.6)
            try:
                self.player.speak(
                    text=spoken,
                    display_text=display,
                    interrupt=False,
                    source=source,
                    record_chat=True,
                )
            except Exception as e:
                log(f"[onboarding] speak failed: {e}")

        threading.Thread(target=_speak_bg, name="onboarding-welcome", daemon=True).start()

    def ensure_window_visible(self, reason: str = "sensory") -> None:
        """隐私可见性保障：绑定浮窗模式下，发生看屏/开麦/陪看采集时若浮窗未打开，自动弹出浮窗告知用户。"""
        if os.name != "nt" or not bool(self.config.get("close_window_shutdown_gateway", True)):
            return
        now = time.monotonic()
        if (now - self._last_auto_open_win_ts) < 15.0:
            return
        try:
            if self.window._find_hwnds():
                return
        except Exception:
            return
        now_ts = int(time.time())
        st = _read_user_closed_state()
        recent_opens = [t for t in st.get("auto_open_times", []) if (now_ts - t) <= 600]
        if len(recent_opens) >= 2:
            log(f"[win] auto-open skipped: reached 10min limit ({len(recent_opens)}/2)")
            return
        self._last_auto_open_win_ts = now
        recent_opens.append(now_ts)
        _write_user_closed_state(auto_open_times=recent_opens)

        def _open_bg() -> None:
            try:
                log(f"[win] auto-opening floating window for sensory access reason={reason}")
                self.window.open(
                    topmost=bool(self.config.get("window_default_topmost", True)),
                    opacity=float(self.config.get("window_default_opacity", 0.92)),
                )
            except Exception as e:
                log(f"[win] auto-open failed: {e}")

        threading.Thread(target=_open_bg, name="win-auto-open", daemon=True).start()

    def _load_config(self) -> None:
        loaded = False
        if CONFIG_FILE.exists():
            try:
                saved = yaml.safe_load(CONFIG_FILE.read_text(encoding="utf-8"))
                if isinstance(saved, dict):
                    self.config.update(saved)
                    loaded = True
            except Exception as e:
                log(f"[cfg] load yml failed: {e}")
        elif LEGACY_CONFIG_FILE.exists():
            try:
                saved = json.loads(LEGACY_CONFIG_FILE.read_text(encoding="utf-8"))
                if isinstance(saved, dict):
                    self.config.update(saved)
                    loaded = True
                    log("[cfg] migrated legacy config.json -> config.yml")
            except Exception as e:
                log(f"[cfg] load legacy json failed: {e}")
        # Ensure per-host dual voices have sensible defaults if config had empty {}
        if not self.config.get("tts_voice_by_source"):
            self.config["tts_voice_by_source"] = dict(DEFAULT_CONFIG["tts_voice_by_source"])
        if loaded and not CONFIG_FILE.exists():
            self.save_config()

    def save_config(self) -> None:
        sections = [
            ("# 1. 路由与唤醒", ["active_target", "active_targets", "callout_routing", "dsh_session_id", "feiyu_bridge_url", "feiyu_session_key", "feiyu_surfcore_dir", "online_grace_sec"]),
            ("# 2. 麦克风与 VAD 断句", ["barge_in", "barge_in_frames", "input_device", "output_device", "vad_min_silence", "vad_min_speech", "rms_floor", "auto_sleep_sec"]),
            ("# 3. 语音合成 (TTS)", ["tts_endpoint", "tts_mode", "tts_character", "tts_local_fallback", "tts_voice_by_source", "tts_sr", "tts_max_chars"]),
            ("# 4. 屏幕与陪看", ["auto_attach_screen", "frame_default_width", "frame_default_quality", "watch_pace", "watch_active_notify", "watch_interval_sec", "watch_threshold", "watch_cooldown_sec", "watch_keepalive_sec", "watch_max_wakes", "watch_max_unacked", "watch_region"]),
            ("# 5. 浮窗与图片上传", ["window_default_topmost", "window_default_opacity", "close_window_shutdown_gateway", "onboarding_welcomed", "chat_display_max_chars", "upload_max_dim", "upload_jpeg_quality", "upload_compress_threshold_kb"]),
            ("# 6. 数据存储与清理", ["data_dir", "auto_clean_enabled", "auto_clean_days"]),
        ]
        try:
            lines = [
                "# Sense Gateway / live-voice-mcp 统一配置文件 (YAML)",
                "# 修改后保存并重启感官网关生效；或在浮窗「⚙️ → 🧩 全部参数」中直接热保存。",
                "# 注：火山复刻密钥单独隔离存放在 volc_voices.json，不在此文件中。",
                "",
            ]
            written: set[str] = set()
            for title, keys in sections:
                block = {k: self.config[k] for k in keys if k in self.config}
                if block:
                    lines.append(title)
                    lines.append(yaml.safe_dump(block, allow_unicode=True, sort_keys=False, default_flow_style=False).rstrip())
                    lines.append("")
                    written.update(block.keys())
            extra = {k: v for k, v in self.config.items() if k not in written}
            if extra:
                lines.append("# 6. 其他参数")
                lines.append(yaml.safe_dump(extra, allow_unicode=True, sort_keys=False, default_flow_style=False).rstrip())
                lines.append("")
            CONFIG_FILE.write_text("\n".join(lines), encoding="utf-8")
        except Exception as e:
            log(f"[cfg] save failed: {e}")

    def update_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        restart_mic = False
        # 若切换了陪看节奏预设，先展开该预设的默认参数（允许同次 patch 显式覆盖单项）
        if "watch_pace" in patch:
            pace_key = str(patch.get("watch_pace") or "").strip().lower()
            if pace_key in WATCH_PACES:
                preset = WATCH_PACES[pace_key]
                self.config["watch_pace"] = pace_key
                for pk in ("watch_interval_sec", "watch_threshold", "watch_cooldown_sec", "watch_keepalive_sec"):
                    if pk not in patch:
                        self.config[pk] = preset[pk]
        for k, v in patch.items():
            if k in DEFAULT_CONFIG:
                if k == "watch_region":
                    self.config[k] = ScreenWatcher.normalize_watch_region(v)
                    continue
                if k in ("input_device", "vad_min_silence", "vad_min_speech") and self.config.get(k) != v:
                    restart_mic = True
                self.config[k] = v
        if patch.get("watch_active_notify") is True:
            self.watcher.reset_wakes(reset_total=False)
        # 双向同步 active_targets（多选列表）与 active_target（兼容单选字段）
        if "active_targets" in patch and isinstance(patch["active_targets"], list):
            seen: list[str] = []
            for item in patch["active_targets"]:
                s = str(item or "").strip()
                if s and s not in seen:
                    seen.append(s)
            self.config["active_targets"] = seen
            self.config["active_target"] = seen[0] if seen else ""
        elif "active_target" in patch:
            t = str(patch["active_target"] or "").strip()
            self.config["active_target"] = t
            self.config["active_targets"] = [t] if t else []
        if "data_dir" in patch:
            try:
                apply_data_dir(self.config.get("data_dir", ""))
            except Exception as e:
                return {"ok": False, "error": f"无效的存储目录: {e}"}
        self.save_config()
        if restart_mic and self.mic.running:
            self.mic.stop()
            self.mic.start()
        self.bus.publish("config", {"config": self.config})
        return {"ok": True, "config": self.config}

    def _dir_stats(self, path: Path) -> dict[str, Any]:
        files = 0
        total = 0
        if path.exists() and path.is_dir():
            for p in path.rglob("*"):
                if p.is_file():
                    files += 1
                    try:
                        total += p.stat().st_size
                    except OSError:
                        pass
        return {"path": str(path), "files": files, "bytes": total}

    def get_storage_info(self) -> dict[str, Any]:
        chat_bytes = CHAT_FILE.stat().st_size if CHAT_FILE.exists() else 0
        return {
            "ok": True,
            "default_dir": str(BASE_DIR),
            "data_dir": str(DATA_DIR),
            "custom_data_dir": str(self.config.get("data_dir", "") or ""),
            "auto_clean_enabled": bool(self.config.get("auto_clean_enabled", False)),
            "auto_clean_days": int(self.config.get("auto_clean_days", 7) or 7),
            "items": {
                "chat": {"path": str(CHAT_FILE), "files": 1 if CHAT_FILE.exists() else 0, "bytes": chat_bytes},
                "uploads": self._dir_stats(UPLOAD_DIR),
                "frames": self._dir_stats(FRAMES_DIR),
                "cache": self._dir_stats(CACHE_DIR),
            },
        }

    def open_storage_dir(self, kind: str = "data") -> dict[str, Any]:
        k = str(kind or "data").strip().lower()
        if k == "config":
            if not CONFIG_FILE.exists():
                self.save_config()
            try:
                os.startfile(str(CONFIG_FILE))
                return {"ok": True, "path": str(CONFIG_FILE)}
            except Exception as e:
                return {"ok": False, "error": str(e), "path": str(CONFIG_FILE)}
        mapping = {
            "data": DATA_DIR,
            "chat": DATA_DIR,
            "uploads": UPLOAD_DIR,
            "frames": FRAMES_DIR,
            "cache": CACHE_DIR,
        }
        target = mapping.get(k, DATA_DIR)
        target.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(target))
            return {"ok": True, "path": str(target)}
        except Exception as e:
            return {"ok": False, "error": str(e), "path": str(target)}

    def clean_storage(self, kind: str = "all", older_than_days: float = 0.0) -> dict[str, Any]:
        targets_map = {
            "uploads": [UPLOAD_DIR],
            "frames": [FRAMES_DIR],
            "cache": [CACHE_DIR],
            "all": [UPLOAD_DIR, FRAMES_DIR, CACHE_DIR],
        }
        dirs = targets_map.get(str(kind or "all").strip().lower(), [])
        cutoff = time.time() - max(0.0, float(older_than_days)) * 86400.0 if older_than_days > 0 else None
        removed = 0
        freed = 0
        for d in dirs:
            if not d.exists():
                continue
            for p in list(d.iterdir()):
                if not p.is_file():
                    continue
                try:
                    st = p.stat()
                    if cutoff is not None and st.st_mtime >= cutoff:
                        continue
                    sz = st.st_size
                    p.unlink()
                    removed += 1
                    freed += sz
                except OSError:
                    pass
        if removed > 0:
            log(f"[storage] cleaned kind={kind} older_days={older_than_days} removed={removed} freed={freed}")
        return {"ok": True, "kind": kind, "removed": removed, "freed_bytes": freed, "storage": self.get_storage_info()}

    def _auto_clean_loop(self) -> None:
        time.sleep(30)
        while True:
            try:
                if bool(self.config.get("auto_clean_enabled", False)):
                    days = max(1, int(self.config.get("auto_clean_days", 7) or 7))
                    self.clean_storage(kind="all", older_than_days=float(days))
            except Exception as e:
                log(f"[storage] auto_clean error: {e}")
            time.sleep(6 * 3600)

    def _watch_window_close_loop(self) -> None:
        if os.name != "nt":
            return
        seen_window = False
        miss_count = 0
        time.sleep(2.0)
        while True:
            try:
                hwnds = self.window._find_hwnds()
                if hwnds:
                    seen_window = True
                    miss_count = 0
                    self._last_sensory_ts = time.monotonic()
                elif not seen_window:
                    # 无窗模式空闲守恒：绑定浮窗模式下，窗口不可见超过 10 分钟且无感官活动则自动退出
                    if (
                        bool(self.config.get("close_window_shutdown_gateway", True))
                        and (time.monotonic() - self._last_sensory_ts) >= 600.0
                        and not self.mic.running
                    ):
                        log("[win] headless gateway idle >10min without floating window, shutting down cleanly...")
                        try:
                            self.bus.publish("gateway_stopping", {"reason": "headless_idle_timeout", "ts": int(time.time() * 1000)})
                            self.chat.request_stop_loop(reason="headless_idle_timeout", target="all")
                            time.sleep(0.35)
                        except Exception:
                            pass
                        os._exit(0)
                elif seen_window:
                    miss_count += 1
                    if miss_count >= 2:
                        if not bool(self.config.get("close_window_shutdown_gateway", True)):
                            seen_window = False
                            miss_count = 0
                            continue
                        log("[win] floating window closed by user, shutting down gateway cleanly...")
                        _write_user_closed_state(closed_at=int(time.time()))
                        try:
                            self.bus.publish("gateway_stopping", {"reason": "window_closed", "ts": int(time.time() * 1000)})
                        except Exception:
                            pass
                        try:
                            self.chat.request_stop_loop(reason="window_closed", target="all")
                        except Exception:
                            pass
                        try:
                            time.sleep(0.35)
                        except Exception:
                            pass
                        try:
                            self.mic.stop()
                        except Exception:
                            pass
                        try:
                            self.watcher.stop()
                        except Exception:
                            pass
                        try:
                            self.player.stop(reason="window_closed")
                        except Exception:
                            pass
                        time.sleep(0.4)
                        log("[gateway] exited cleanly after window close")
                        os._exit(0)
            except Exception as e:
                log(f"[win] close watcher err: {e}")
            time.sleep(1.0)

    def list_devices(self) -> dict[str, Any]:
        devices = sd.query_devices()
        hostapis = sd.query_hostapis()
        default_in, default_out = sd.default.device
        inputs = []
        outputs = []
        for idx, d in enumerate(devices):
            api_name = hostapis[d["hostapi"]]["name"] if d["hostapi"] < len(hostapis) else ""
            item = {
                "id": idx,
                "name": d["name"],
                "hostapi": api_name,
                "max_input_channels": d["max_input_channels"],
                "max_output_channels": d["max_output_channels"],
            }
            if d["max_input_channels"] > 0:
                inputs.append(item)
            if d["max_output_channels"] > 0:
                outputs.append(item)
        return {
            "ok": True,
            "default_input": int(default_in) if default_in is not None else None,
            "default_output": int(default_out) if default_out is not None else None,
            "selected_input": self.config.get("input_device"),
            "selected_output": self.config.get("output_device"),
            "inputs": inputs,
            "outputs": outputs,
        }

    def health(self, probe_frame: bool = False) -> dict[str, Any]:
        if probe_frame or self.watcher.frame_ok is None:
            self.watcher.probe_frame()
        grace = float(self.config.get("online_grace_sec", 180.0) or 180.0)
        waiters_by_target, online_targets = self.chat.waiters_snapshot(grace_sec=grace)
        return {
            "ok": True,
            "service": "sense-gateway",
            "version": APP_VERSION,
            "pid": os.getpid(),
            "started_at": self.started_at,
            "seq": self.bus.seq,
            "last_msg_seq": self.chat.last_msg_seq,
            "loop_active": self.chat.loop_active,
            "waiters_by_target": waiters_by_target,
            "online_targets": online_targets,
            "hosts": self.hosts.list_hosts(),
            "voxd_ok": self.player.probe_voxd(),
            "frame_ok": bool(self.watcher.frame_ok),
            "frame_error": self.watcher.frame_error,
            "mic_running": self.mic.running,
            "asr_loaded": self.mic.asr_loaded,
            "asr_models_ok": self.mic.asr_models_ok,
            "asr_models_dir": str(ASR_MODELS_DIR),
            "speech_active": self.mic.speech_active,
            "mic_error": self.mic.last_error,
            "tts_speaking": self.player.speaking,
            "barge_in_count": self.player.barge_in_count,
            "watch_running": self.watcher.running,
            "watch_pace": str(self.config.get("watch_pace", "normal") or "normal"),
            "watch_ring_count": len(self.watcher._ring),
            "watch_region": ScreenWatcher.normalize_watch_region(self.config.get("watch_region")),
            "window_visible": bool(self.window._find_hwnds()) if os.name == "nt" else False,
            "user_closed_at": _read_user_closed_state().get("closed_at"),
            "auto_open_count": len([t for t in _read_user_closed_state().get("auto_open_times", []) if (int(time.time()) - t) <= 600]),
            "config": self.config,
        }

    def _resolve_surfcore_dir(self) -> Path | None:
        raw = str(self.config.get("feiyu_surfcore_dir") or os.environ.get("SURFCORE_DIR") or "").strip()
        candidates = [Path(raw)] if raw else []
        candidates.extend([Path.home() / "surfcore", Path(r"D:\surfcore")])
        for p in candidates:
            if p and (p / "config.json").is_file():
                return p
        return None

    def list_feiyu_sessions(self) -> dict[str, Any]:
        sc_dir = self._resolve_surfcore_dir()
        selected = str(self.config.get("feiyu_session_key") or "").strip()
        bridge_url = str(self.config.get("feiyu_bridge_url") or "http://127.0.0.1:3100").strip()
        sessions: list[dict[str, Any]] = []
        default_key = ""
        if sc_dir:
            try:
                cfg = json.loads((sc_dir / "config.json").read_text(encoding="utf-8"))
                owner = str(cfg.get("ownerQQ") or (cfg.get("admin") or {}).get("qq") or "").strip()
                if owner:
                    default_key = f"private:{owner}"
                allow = cfg.get("allow") or {}
                for qq in allow.get("private") or []:
                    q = str(qq).strip()
                    if not q:
                        continue
                    k = f"private:{q}"
                    is_owner = (q == owner)
                    sessions.append({
                        "key": k,
                        "type": "private",
                        "label": f"私聊 {q}" + ("（默认主人）" if is_owner else ""),
                        "is_default": is_owner,
                    })
                for grp in allow.get("groups") or []:
                    g = str(grp).strip()
                    if not g:
                        continue
                    sessions.append({
                        "key": f"group:{g}",
                        "type": "group",
                        "label": f"群聊 {g}",
                        "is_default": False,
                    })
            except Exception as e:
                return {"ok": False, "error": str(e), "selected": selected, "bridge_url": bridge_url, "sessions": []}
        return {
            "ok": True,
            "surfcore_dir": str(sc_dir) if sc_dir else "",
            "bridge_url": bridge_url,
            "default_key": default_key,
            "selected": selected,
            "sessions": sessions,
        }

    def _parse_ver_tuple(self, v: str) -> tuple[int, ...]:
        nums = re.findall(r"\d+", str(v or ""))
        return tuple(int(x) for x in nums[:4]) if nums else (0,)

    def _is_speakdock_repo(self, d: Path) -> bool:
        try:
            if not (d / ".git").exists():
                return False
            pkg_file = d / "package.json"
            if not (d / "VERSION").is_file() or not pkg_file.is_file():
                return False
            pkg = json.loads(pkg_file.read_text(encoding="utf-8"))
            return str(pkg.get("name") or "").strip().lower() == "speakdock"
        except Exception:
            return False

    def check_update(self) -> dict[str, Any]:
        repo = os.environ.get("SPEAKDOCK_GITHUB_REPO", "gggoe/SpeakDock").strip()
        npm_pkg = os.environ.get("SPEAKDOCK_NPM_PKG", "speakdock-mcp").strip()
        release_url = f"https://github.com/{repo}/releases"
        update_script = BASE_DIR / "scripts" / "update.ps1"
        is_git = self._is_speakdock_repo(BASE_DIR) or self._is_speakdock_repo(BASE_DIR.parent)
        norm_base = str(BASE_DIR).replace("\\", "/").lower()
        install_kind = "source" if is_git else ("plugin" if "/node_modules/" in norm_base else "portable")
        can_auto = bool(update_script.is_file() and is_git)
        update_cmd = f"dsh plugin add github:{repo}" if install_kind == "plugin" else ""
        if install_kind == "source" and not can_auto:
            update_hint = "已检测到 SpeakDock 仓库，但缺少 scripts/update.ps1，请在仓库根目录手动运行 git pull"
        elif install_kind == "source":
            update_hint = "点击下方按钮自动拉取更新并重启网关"
        elif install_kind == "plugin":
            update_hint = f"插件安装模式：请在终端运行 {update_cmd}，完成后重启网关"
        else:
            update_hint = "便携目录模式：请点击下载新版覆盖更新（保留 config.yml）"

        sources = [
            ("github", f"https://raw.githubusercontent.com/{repo}/main/VERSION", "text"),
            ("npmjs", f"https://registry.npmjs.org/{npm_pkg}", "npm"),
            ("npmmirror", f"https://registry.npmmirror.com/{npm_pkg}", "npm"),
        ]
        latest = ""
        used_source = ""
        last_err = ""
        for src_name, url, fmt in sources:
            try:
                req = urllib.request.Request(url, headers={"User-Agent": f"SpeakDock/{APP_VERSION}"})
                with urllib.request.urlopen(req, timeout=5.0) as resp:
                    raw = resp.read().decode("utf-8", errors="ignore").strip()
                if fmt == "text":
                    cand = raw.splitlines()[0].strip() if raw else ""
                else:
                    data = json.loads(raw)
                    cand = str((data.get("dist-tags") or {}).get("latest") or "").strip()
                if cand and re.search(r"\d+\.\d+", cand):
                    latest = cand
                    used_source = src_name
                    break
            except Exception as e:
                last_err = f"{src_name}: {e}"

        if not latest:
            return {
                "ok": False,
                "current": APP_VERSION,
                "latest": "",
                "has_update": False,
                "install_kind": install_kind,
                "can_auto_update": can_auto,
                "update_hint": update_hint,
                "update_cmd": update_cmd,
                "release_url": release_url,
                "error": last_err or "无法连接更新源",
            }
        has_upd = self._parse_ver_tuple(latest) > self._parse_ver_tuple(APP_VERSION)
        return {
            "ok": True,
            "current": APP_VERSION,
            "latest": latest,
            "source": used_source,
            "has_update": has_upd,
            "install_kind": install_kind,
            "can_auto_update": can_auto,
            "update_hint": update_hint,
            "update_cmd": update_cmd,
            "release_url": release_url,
        }

    def apply_update(self) -> dict[str, Any]:
        update_script = BASE_DIR / "scripts" / "update.ps1"
        if not update_script.is_file():
            return {"ok": False, "error": "未找到 update.ps1，请前往 GitHub 手动下载最新版本"}
        is_git = self._is_speakdock_repo(BASE_DIR) or self._is_speakdock_repo(BASE_DIR.parent)
        if not is_git:
            return {"ok": False, "error": "当前目录非 Git 仓库，请前往 GitHub 下载覆盖更新"}
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden", "-File", str(update_script)],
            cwd=str(BASE_DIR),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
        )
        log("[update] launched gateway/scripts/update.ps1")
        return {"ok": True, "started": True}

    def list_dsh_sessions(self) -> dict[str, Any]:
        script = BASE_DIR / "list-dsh-sessions.mjs"
        node_exe = Path(os.environ.get("SENSE_NODE_EXE", "node"))
        if not node_exe.exists():
            node_exe = Path("node")
        if not script.exists():
            return {"ok": False, "error": f"list script missing: {script}", "sessions": []}
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            [str(node_exe), str(script)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=12.0,
            creationflags=creationflags,
        )
        out = (proc.stdout or "").strip()
        if proc.returncode == 0 and out:
            try:
                data = json.loads(out)
                data["selected"] = self.config.get("dsh_session_id", "")
                return data
            except Exception:
                pass
        return {"ok": False, "error": (proc.stderr or "").strip()[:200] or "failed", "sessions": []}

    def wake_host(self, target: str, session_id: str = "") -> dict[str, Any]:
        if target == "dsh":
            script = BASE_DIR / "wake-dsh.mjs"
            node_exe = Path(os.environ.get("SENSE_NODE_EXE", "node"))
            if not node_exe.exists():
                node_exe = Path("node")
            if not script.exists():
                return {"ok": False, "error": f"wake script missing: {script}"}
            sid = session_id or str(self.config.get("dsh_session_id") or "")
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            proc = subprocess.run(
                [str(node_exe), str(script), sid],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="ignore",
                timeout=15.0,
                creationflags=creationflags,
            )
            out = (proc.stdout or "").strip()
            err = (proc.stderr or "").strip()
            if proc.returncode == 0:
                log(f"[wake] dsh wake ok: {out[:160]}")
                try:
                    return json.loads(out)
                except Exception:
                    return {"ok": True, "target": "dsh", "raw": out}
            log(f"[wake] dsh wake failed: {err[:200]}")
            return {"ok": False, "target": "dsh", "error": err or f"exit {proc.returncode}"}
        if target == "feiyu_qq":
            candidates = [
                BASE_DIR / "feiyu-voice-adapter.mjs",
                BASE_DIR.parent / "plugins" / "surfcore" / "feiyu-voice-adapter.mjs",
            ]
            script = next((p for p in candidates if p.is_file()), None)
            if not script:
                return {"ok": False, "error": "feiyu-voice-adapter.mjs not found"}
            node_exe = Path(os.environ.get("SENSE_NODE_EXE", "node"))
            env = dict(os.environ)
            if self.config.get("feiyu_bridge_url"):
                env["SURFCORE_BRIDGE_URL"] = str(self.config["feiyu_bridge_url"]).strip()
            if session_id or self.config.get("feiyu_session_key"):
                env["SURFCORE_SESSION_KEY"] = str(session_id or self.config.get("feiyu_session_key") or "").strip()
            sc_dir = self._resolve_surfcore_dir()
            if sc_dir:
                env["SURFCORE_DIR"] = str(sc_dir)
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            subprocess.Popen(
                [str(node_exe), str(script)],
                cwd=str(BASE_DIR),
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )
            log(f"[wake] launched feiyu-voice-adapter.mjs key={env.get('SURFCORE_SESSION_KEY') or '(default)'}")
            return {"ok": True, "target": "feiyu_qq", "launched": True, "session_key": env.get("SURFCORE_SESSION_KEY") or ""}
        if target == "antigravity":
            return {
                "ok": False,
                "manual_required": True,
                "target": "antigravity",
                "hint": "请在反重力侧边栏点「▶ 开始语音会话」或在对话中说「猫猫进语音」",
            }
        return {
            "ok": False,
            "manual_required": True,
            "target": target,
            "hint": "QQ 肥鱼虚拟声卡通话尚未绑定，后续接入后可一键上线",
        }

    def shutdown(self) -> None:
        log("[gateway] shutting down...")
        self.mic.stop()
        self.watcher.stop()
        self.player.stop(reason="shutdown")

        def _force_exit() -> None:
            if self.server:
                try:
                    self.server.shutdown()
                except Exception:
                    pass
            time.sleep(0.15)
            os._exit(0)

        threading.Thread(target=_force_exit, daemon=True).start()


def make_handler(gw: SenseGateway):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args) -> None:
            # Keep stderr clean; important logs are emitted explicitly
            pass

        def _allowed_origin(self) -> str | None:
            origin = (self.headers.get("Origin") or "").strip()
            if not origin:
                return None
            allowed = {
                f"http://127.0.0.1:{gw.window.port}",
                f"http://localhost:{gw.window.port}",
            }
            return origin if origin in allowed else ""

        def _reject_cross_origin(self) -> bool:
            origin = (self.headers.get("Origin") or "").strip()
            if origin and self._allowed_origin() == "":
                body = json.dumps({"ok": False, "error": "forbidden origin"}, ensure_ascii=False).encode("utf-8")
                self.send_response(403)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return True
            return False

        def _cors(self) -> None:
            origin = self._allowed_origin()
            if origin:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")

        def _send_json(self, status: int, obj: Any) -> None:
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self._cors()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or "0")
            if length <= 0:
                return {}
            raw = self.rfile.read(length)
            return json.loads(raw.decode("utf-8"))

        def do_OPTIONS(self) -> None:
            if self._reject_cross_origin():
                return
            self.send_response(204)
            self._cors()
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self) -> None:
            if self._reject_cross_origin():
                return
            parsed = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(parsed.query)

            try:
                if parsed.path in ("/", "/health"):
                    probe_f = qs.get("probe_frame", ["0"])[0] in ("1", "true", "yes")
                    self._send_json(200, gw.health(probe_frame=probe_f))
                elif parsed.path in ("/ui", "/ui/"):
                    html_file = UI_DIR / "index.html"
                    if not html_file.exists():
                        self._send_json(404, {"ok": False, "error": "UI file missing"})
                    else:
                        body = html_file.read_bytes()
                        self.send_response(200)
                        self._cors()
                        self.send_header("Content-Type", "text/html; charset=utf-8")
                        self.send_header("Cache-Control", "no-cache")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                elif parsed.path.startswith("/uploads/"):
                    fname = parsed.path[len("/uploads/"):]
                    if not re.fullmatch(r"[A-Za-z0-9._-]+", fname):
                        self._send_json(400, {"ok": False, "error": "invalid filename"})
                    else:
                        fpath = (UPLOAD_DIR / fname).resolve()
                        if not str(fpath).startswith(str(UPLOAD_DIR.resolve())) or not fpath.is_file():
                            self._send_json(404, {"ok": False, "error": "file not found"})
                        else:
                            ext = fpath.suffix.lower()
                            ctype = {
                                ".png": "image/png",
                                ".jpg": "image/jpeg",
                                ".jpeg": "image/jpeg",
                                ".webp": "image/webp",
                                ".gif": "image/gif",
                            }.get(ext, "application/octet-stream")
                            data = fpath.read_bytes()
                            self.send_response(200)
                            self._cors()
                            self.send_header("Content-Type", ctype)
                            self.send_header("Cache-Control", "public, max-age=86400")
                            self.send_header("Content-Length", str(len(data)))
                            self.end_headers()
                            self.wfile.write(data)
                elif parsed.path == "/storage":
                    self._send_json(200, gw.get_storage_info())
                elif parsed.path == "/update/check":
                    self._send_json(200, gw.check_update())
                elif parsed.path == "/devices":
                    self._send_json(200, gw.list_devices())
                elif parsed.path == "/tts/volc":
                    self._send_json(200, {"ok": True, "voices": [gw.player.mask_volc(x) for x in gw.player.load_volc_voices()]})
                elif parsed.path == "/tts/voices":
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "tts_mode": gw.config.get("tts_mode", "online"),
                            "tts_voice_by_source": gw.config.get("tts_voice_by_source", {}),
                            "tts_local_fallback": gw.config.get("tts_local_fallback", "voxd:huayan"),
                            "voices": gw.player.list_voices(),
                        },
                    )
                elif parsed.path == "/hosts":
                    self._send_json(200, {"ok": True, "hosts": gw.hosts.list_hosts()})
                elif parsed.path == "/host/dsh/sessions":
                    self._send_json(200, gw.list_dsh_sessions())
                elif parsed.path == "/host/feiyu/sessions":
                    self._send_json(200, gw.list_feiyu_sessions())
                elif parsed.path == "/frame/meta":
                    self._send_json(200, gw.watcher.get_meta())
                elif parsed.path == "/frame":
                    gw.touch_sensory()
                    if qs.get("open_window", ["0"])[0] in ("1", "true", "yes"):
                        gw.ensure_window_visible(reason="frame_explicit")
                    monitor = int(qs.get("monitor", ["1"])[0])
                    width = int(qs.get("width", [str(gw.config.get("frame_default_width", 798))])[0])
                    quality = int(qs.get("quality", [str(gw.config.get("frame_default_quality", 75))])[0])
                    strip = qs.get("strip", ["0"])[0] in ("1", "true", "yes")
                    has_frames_param = "frames" in qs
                    frames_n = int(qs.get("frames", ["6"])[0])
                    if "pack" in qs:
                        pack = qs.get("pack", ["single"])[0]
                    else:
                        pack = "grid" if (has_frames_param and frames_n > 1) else "single"
                    cols_n = int(qs.get("cols", ["2"])[0])
                    grid_w = int(qs.get("w", ["798"])[0])
                    grid_h = int(qs.get("h", ["462"])[0])
                    span_sec = float(qs.get("span", ["0"])[0] or 0)
                    stamp = qs.get("stamp", ["1"])[0] not in ("0", "false", "no")
                    highlight = qs.get("highlight", ["0"])[0] in ("1", "true", "yes")
                    use_region = qs.get("use_region", ["0"])[0] in ("1", "true", "yes")
                    adaptive = qs.get("adaptive", ["1"])[0] not in ("0", "false", "no")
                    max_bytes = int(qs.get("max_bytes", ["0"])[0] or 0)
                    region_param = qs.get("region", [""])[0].strip()
                    region_tuple = None
                    if region_param:
                        parts = [float(p.strip()) for p in region_param.split(",")]
                        if len(parts) == 4 and parts[2] > 0 and parts[3] > 0:
                            region_tuple = (parts[0], parts[1], parts[2], parts[3])
                    inc_b64 = qs.get("base64", ["0"])[0] in ("1", "true", "yes")
                    raw = qs.get("raw", ["0"])[0] in ("1", "true", "yes")
                    res = gw.watcher.grab_frame(
                        monitor=monitor,
                        max_width=width,
                        quality=quality,
                        strip=strip,
                        pack=pack,
                        frames=frames_n,
                        cols=cols_n,
                        w=grid_w,
                        h=grid_h,
                        region=region_tuple,
                        include_base64=inc_b64 and not raw,
                        span=span_sec,
                        stamp=stamp,
                        highlight=highlight,
                        use_region=use_region,
                        max_bytes=max_bytes,
                        adaptive=adaptive,
                    )
                    if raw:
                        img_bytes = Path(res["path"]).read_bytes()
                        self.send_response(200)
                        self._cors()
                        self.send_header("Content-Type", "image/jpeg")
                        self.send_header("Content-Length", str(len(img_bytes)))
                        self.end_headers()
                        self.wfile.write(img_bytes)
                    else:
                        self._send_json(200, res)
                elif parsed.path == "/chat/history":
                    limit = int(qs.get("limit", ["60"])[0])
                    self._send_json(200, gw.chat.history(limit=limit))
                elif parsed.path == "/chat/wait":
                    after_seq = int(qs.get("after_seq", ["0"])[0])
                    target = qs.get("target", ["antigravity"])[0]
                    timeout_sec = float(qs.get("timeout_sec", ["45"])[0])
                    claim_all = qs.get("claim_all", ["1"])[0] not in ("0", "false", "no")
                    client_id = qs.get("client_id", [""])[0]
                    gw.auto_focus_on_join(target)
                    self._send_json(
                        200,
                        gw.chat.wait_input(
                            after_seq=after_seq,
                            target=target,
                            timeout_sec=timeout_sec,
                            claim_all=claim_all,
                            client_id=client_id,
                        ),
                    )
                elif parsed.path == "/events/poll":
                    since = int(qs.get("since", ["0"])[0])
                    wait_ms = min(5000, max(0, int(qs.get("wait_ms", ["0"])[0])))
                    seq, events = gw.bus.get_since(since=since, wait_ms=wait_ms)
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "seq": seq,
                            "events": events,
                            "health": gw.health(),
                        },
                    )
                elif parsed.path == "/events":
                    since = int(qs.get("since", ["0"])[0])
                    self.send_response(200)
                    self._cors()
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "keep-alive")
                    self.end_headers()
                    cur_seq = since
                    # Send initial health snapshot
                    init_payload = json.dumps({"type": "hello", "health": gw.health()}, ensure_ascii=False)
                    self.wfile.write(f"event: hello\ndata: {init_payload}\n\n".encode("utf-8"))
                    self.wfile.flush()
                    while True:
                        new_seq, events = gw.bus.get_since(since=cur_seq, wait_ms=15000)
                        if events:
                            for ev in events:
                                line = json.dumps(ev, ensure_ascii=False)
                                self.wfile.write(f"id: {ev['seq']}\nevent: {ev['type']}\ndata: {line}\n\n".encode("utf-8"))
                            self.wfile.flush()
                            cur_seq = new_seq
                        else:
                            self.wfile.write(b": keepalive\n\n")
                            self.wfile.flush()
                else:
                    self._send_json(404, {"ok": False, "error": f"not found: {parsed.path}"})
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass
            except Exception as e:
                log(f"[http] GET {parsed.path} error: {e}")
                try:
                    self._send_json(500, {"ok": False, "error": str(e)})
                except Exception:
                    pass

        def do_POST(self) -> None:
            if self._reject_cross_origin():
                return
            parsed = urllib.parse.urlparse(self.path)
            try:
                body = self._read_json()
                if parsed.path == "/config":
                    self._send_json(200, gw.update_config(body))
                elif parsed.path == "/mic/start":
                    gw.touch_sensory()
                    gw.ensure_window_visible(reason="mic")
                    self._send_json(200, gw.mic.start())
                elif parsed.path == "/mic/stop":
                    self._send_json(200, gw.mic.stop())
                elif parsed.path == "/tts":
                    text = body.get("text", "")
                    source = str(body.get("source", "client"))
                    res = gw.player.speak(
                        text=text,
                        character=body.get("character"),
                        interrupt=bool(body.get("interrupt", True)),
                        clean_markdown=bool(body.get("clean_markdown", True)),
                        max_chars=body.get("max_chars"),
                        source=source,
                        display_text=body.get("display_text"),
                        record_chat=bool(body.get("record_chat", True)),
                        preview=bool(body.get("preview", False)),
                    )
                    if res.get("ok") and body.get("after_seq") is not None:
                        try:
                            res["pending_user_messages"] = gw.chat.unread_for(source, int(body["after_seq"]))
                        except Exception:
                            res["pending_user_messages"] = []
                    if bool(body.get("leave_loop", False)):
                        gw.chat.mark_offline(source)
                    self._send_json(200 if res.get("ok") else 400, res)
                elif parsed.path == "/tts/volc/add":
                    try:
                        item = gw.player.upsert_volc_voice(body)
                        gw.bus.publish("config", {"config": gw.config})
                        self._send_json(200, {"ok": True, "voice": item})
                    except ValueError as e:
                        self._send_json(400, {"ok": False, "error": str(e)})
                elif parsed.path == "/tts/volc/delete":
                    removed = gw.player.delete_volc_voice(str(body.get("id", "")).strip())
                    self._send_json(200, {"ok": True, "removed": removed})
                elif parsed.path == "/hosts/register":
                    host = gw.hosts.register(body)
                    if body.get("voice"):
                        vm = dict(gw.config.get("tts_voice_by_source") or {})
                        vm[host["id"]] = str(body["voice"]).strip()
                        gw.config["tts_voice_by_source"] = vm
                        gw.save_config()
                    self._send_json(200, {"ok": True, "host": host})
                elif parsed.path == "/storage/open":
                    self._send_json(200, gw.open_storage_dir(kind=str(body.get("kind", "data"))))
                elif parsed.path == "/update/apply":
                    self._send_json(200, gw.apply_update())
                elif parsed.path == "/storage/clean":
                    self._send_json(
                        200,
                        gw.clean_storage(
                            kind=str(body.get("kind", "all")),
                            older_than_days=float(body.get("older_than_days", 0) or 0),
                        ),
                    )
                elif parsed.path == "/chat/upload":
                    raw_b64 = str(body.get("image_base64", "") or "").strip()
                    mime = str(body.get("mime_type", "image/png") or "image/png").strip().lower()
                    orig_name = str(body.get("filename", "") or "").strip()
                    if "," in raw_b64 and raw_b64.lower().startswith("data:"):
                        header, raw_b64 = raw_b64.split(",", 1)
                        m_mime = re.search(r"data:([^;]+);", header, re.I)
                        if m_mime:
                            mime = m_mime.group(1).lower()
                    if not raw_b64:
                        self._send_json(400, {"ok": False, "error": "empty image_base64"})
                    else:
                        try:
                            img_bytes = base64.b64decode(raw_b64, validate=False)
                        except Exception as e:
                            self._send_json(400, {"ok": False, "error": f"invalid base64: {e}"})
                            return
                        if len(img_bytes) > 12 * 1024 * 1024:
                            self._send_json(413, {"ok": False, "error": "image too large (max 12MB)"})
                            return
                        # 自动压图省流量与模型额度：按 config.yml 中的 upload_* 参数压缩为 JPEG
                        if mime != "image/gif":
                            try:
                                max_dim = max(320, int(gw.config.get("upload_max_dim", 1280) or 1280))
                                q_val = max(30, min(95, int(gw.config.get("upload_jpeg_quality", 82) or 82)))
                                th_kb = max(50, int(gw.config.get("upload_compress_threshold_kb", 350) or 350))
                                with Image.open(io.BytesIO(img_bytes)) as im:
                                    w, h = im.size
                                    if max(w, h) > max_dim or len(img_bytes) > th_kb * 1024:
                                        if max(w, h) > max_dim:
                                            im.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
                                        if im.mode in ("RGBA", "LA", "P"):
                                            bg = Image.new("RGB", im.size, (255, 255, 255))
                                            im_rgba = im.convert("RGBA")
                                            bg.paste(im_rgba, mask=im_rgba.split()[-1])
                                            im_rgb = bg
                                        else:
                                            im_rgb = im.convert("RGB")
                                        out_buf = io.BytesIO()
                                        im_rgb.save(out_buf, format="JPEG", quality=q_val, optimize=True)
                                        comp = out_buf.getvalue()
                                        if len(comp) < len(img_bytes):
                                            img_bytes = comp
                                            mime = "image/jpeg"
                            except Exception as e:
                                log(f"[upload] image compress skipped: {e}")
                        ext = {
                            "image/png": ".png",
                            "image/jpeg": ".jpg",
                            "image/jpg": ".jpg",
                            "image/webp": ".webp",
                            "image/gif": ".gif",
                        }.get(mime, ".png")
                        UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
                        fname = f"{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}{ext}"
                        fpath = UPLOAD_DIR / fname
                        fpath.write_bytes(img_bytes)
                        self._send_json(
                            200,
                            {
                                "ok": True,
                                "id": fname,
                                "name": orig_name or fname,
                                "path": str(fpath),
                                "url": f"/uploads/{fname}",
                                "mime_type": mime,
                                "size": len(img_bytes),
                            },
                        )
                elif parsed.path == "/chat/send":
                    role = str(body.get("role", "user"))
                    text = str(body.get("text", "")).strip()
                    images = body.get("images") if isinstance(body.get("images"), list) else []
                    record_only = bool(body.get("record_only", False))
                    if not text and not images:
                        self._send_json(400, {"ok": False, "error": "empty text"})
                    elif role == "assistant" or record_only:
                        msg = gw.chat.append_assistant(
                            text=text,
                            spoken="" if record_only else str(body.get("spoken", "")),
                            source=str(body.get("source", "client")),
                        )
                        self._send_json(200, {"ok": True, "record_only": True, "message": msg})
                    else:
                        explicit_target = body.get("target")
                        explicit_targets = body.get("targets")
                        if isinstance(explicit_targets, list):
                            eff_targets: list[str] | None = [str(x).strip() for x in explicit_targets if str(x).strip()]
                            eff_target = eff_targets[0] if eff_targets else ""
                            is_broadcast = False
                        elif explicit_target:
                            eff_target = str(explicit_target).strip()
                            eff_targets = [eff_target] if eff_target else []
                            is_broadcast = False
                        else:
                            raw_targets = gw.config.get("active_targets")
                            if isinstance(raw_targets, list):
                                cur_targets = [str(x).strip() for x in raw_targets if str(x).strip()]
                            else:
                                fb = str(gw.config.get("active_target", "antigravity") or "").strip()
                                cur_targets = [fb] if fb else []
                            base_target = cur_targets[0] if cur_targets else ""
                            eff_target, is_broadcast, switched = gw.hosts.route_callout(
                                text,
                                base_target,
                                enabled=bool(gw.config.get("callout_routing", True)) and bool(text),
                            )
                            if is_broadcast:
                                eff_targets = None
                            elif switched:
                                gw.config["active_target"] = eff_target
                                gw.config["active_targets"] = [eff_target]
                                eff_targets = [eff_target]
                                gw.save_config()
                                gw.bus.publish("focus_switched", {"target": eff_target, "targets": eff_targets, "by": "callout"})
                            else:
                                eff_targets = list(cur_targets)
                                eff_target = eff_targets[0] if eff_targets else ""
                        msg = gw.chat.append_user(
                            text=text,
                            kind=str(body.get("kind", "text")),
                            target=eff_target,
                            targets=eff_targets,
                            broadcast=is_broadcast,
                            images=images,
                        )
                        self._send_json(200, {"ok": True, "message": msg})
                elif parsed.path == "/chat/stop_loop":
                    self._send_json(
                        200,
                        gw.chat.request_stop_loop(
                            reason=str(body.get("reason", "api")),
                            target=body.get("target"),
                        ),
                    )
                elif parsed.path == "/host/wake":
                    target = str(body.get("target", "")).strip()
                    if not target:
                        self._send_json(400, {"ok": False, "error": "missing target"})
                    else:
                        res = gw.wake_host(target=target, session_id=str(body.get("session_id", "")))
                        self._send_json(200, res)
                elif parsed.path == "/chat/clear":
                    self._send_json(200, gw.chat.clear())
                elif parsed.path == "/tts/stop":
                    stopped = gw.player.stop(reason=str(body.get("reason", "api")))
                    self._send_json(200, {"ok": True, "stopped": stopped})
                elif parsed.path == "/watch/start":
                    gw.ensure_window_visible(reason="watch")
                    active_notify = body.get("active_notify")
                    self._send_json(200, gw.watcher.start(active_notify=active_notify))
                elif parsed.path == "/watch/stop":
                    self._send_json(200, gw.watcher.stop())
                elif parsed.path == "/region":
                    norm = ScreenWatcher.normalize_watch_region(body)
                    res = gw.update_config({"watch_region": norm})
                    self._send_json(200, {"ok": True, "watch_region": norm, "config": res.get("config")})
                elif parsed.path == "/window/open":
                    _clear_user_closed_state()
                    self._send_json(
                        200,
                        gw.window.open(
                            width=int(body.get("width", 400)),
                            height=int(body.get("height", 720)),
                            topmost=bool(body.get("topmost", True)),
                            opacity=float(body.get("opacity", 0.92)),
                        ),
                    )
                elif parsed.path == "/window/style":
                    self._send_json(
                        200,
                        gw.window.apply_style(
                            topmost=body.get("topmost"),
                            opacity=body.get("opacity"),
                        ),
                    )
                elif parsed.path == "/shutdown":
                    self._send_json(200, {"ok": True, "shutting_down": True})
                    gw.shutdown()
                else:
                    self._send_json(404, {"ok": False, "error": f"not found: {parsed.path}"})
            except Exception as e:
                log(f"[http] POST {parsed.path} error: {e}")
                try:
                    self._send_json(500, {"ok": False, "error": str(e)})
                except Exception:
                    pass

    return Handler


class QuietThreadingHTTPServer(ThreadingHTTPServer):
    def handle_error(self, request, client_address) -> None:
        exc = sys.exc_info()[1]
        if isinstance(exc, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)):
            return
        super().handle_error(request, client_address)


def main() -> None:
    gw = SenseGateway()
    server = QuietThreadingHTTPServer((DEFAULT_HOST, DEFAULT_PORT), make_handler(gw))
    server.daemon_threads = True
    gw.server = server

    def _sig(_signum, _frame) -> None:
        gw.shutdown()

    signal.signal(signal.SIGINT, _sig)
    signal.signal(signal.SIGTERM, _sig)

    log(f"[gateway] listening on http://{DEFAULT_HOST}:{DEFAULT_PORT} (pid={os.getpid()})")

    # 方案 ③ 启动即开窗：当绑定浮窗模式开启时，确保「网关起 → 窗必开」双向等式成立
    if (
        os.name == "nt"
        and bool(gw.config.get("close_window_shutdown_gateway", True))
        and os.environ.get("SENSE_NO_AUTO_WINDOW", "").strip() != "1"
    ):
        def _startup_open_window() -> None:
            time.sleep(0.8)
            try:
                if not gw.window._find_hwnds():
                    _clear_user_closed_state()
                    log("[win] startup auto-opening floating window (window-bound mode)")
                    gw.window.open(
                        topmost=bool(gw.config.get("window_default_topmost", True)),
                        opacity=float(gw.config.get("window_default_opacity", 0.92)),
                    )
            except Exception as e:
                log(f"[win] startup auto-open failed: {e}")

        threading.Thread(target=_startup_open_window, name="win-startup-open", daemon=True).start()

    try:
        server.serve_forever()
    finally:
        server.server_close()
        log("[gateway] exited cleanly")


if __name__ == "__main__":
    main()
