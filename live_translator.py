# -*- coding: utf-8 -*-
"""
Teams / 任何電腦聲音 即時翻譯字幕（Windows）

流程：喇叭或耳機的輸出聲音 (WASAPI loopback)
      → 依停頓自動切句
      → 主要：Google Gemini（一次完成「聽寫＋翻譯」）
        備援：本機 Whisper 聽寫 → Claude 翻譯
        （Google 額度用完或出錯時自動切到 Claude，恢復後自動切回）
      → 永遠置頂的半透明浮動字幕視窗

用法：
    python live_translator.py                 # 啟動
    python live_translator.py --list-devices  # 列出可錄的輸出裝置（喇叭、耳機）
"""
from __future__ import annotations

import argparse
import collections
import concurrent.futures as cf
import copy
import ctypes
import datetime as dt
import io
import json
import os
import queue
import re
import sys
import threading
import time
import wave
from pathlib import Path

import numpy as np

# 打包成 .exe 後，設定檔和記錄放在 .exe 旁邊
if getattr(sys, "frozen", False):
    APP_DIR = Path(sys.executable).resolve().parent
else:
    APP_DIR = Path(__file__).resolve().parent

CONFIG_PATH = APP_DIR / "config.json"
TRANSCRIPT_DIR = APP_DIR / "transcripts"
# 語音模型放在本機磁碟（程式放在網路磁碟時也不會變慢）
if sys.platform == "win32" and os.environ.get("LOCALAPPDATA"):
    DATA_DIR = Path(os.environ["LOCALAPPDATA"]) / "TeamsTranslator"
else:
    DATA_DIR = APP_DIR / ".data"
MODELS_DIR = DATA_DIR / "models"

DEFAULT_CONFIG: dict = {
    # ---- API 金鑰（可以填多把，會輪流使用）----
    # Google AI Studio 金鑰。留空會改讀環境變數 GEMINI_API_KEY 或 GOOGLE_API_KEY
    "google_api_keys": [],
    # Anthropic（Claude）金鑰。留空會改讀環境變數 ANTHROPIC_API_KEY
    "anthropic_api_keys": [],

    # ---- 使用順序 ----
    # 同一家的多把金鑰輪流使用；某一把額度用完就先跳過它。
    # 這一家全部用完或出錯，才換下一家；恢復後自動切回
    "provider_order": ["google", "claude"],

    # ---- Google（主要）----
    # 辨識模式：accurate（準確，預設）或 fast（快速、便宜）。字幕視窗右鍵選單可以直接切換
    "recognition_mode": "accurate",
    # 快速模式用的模型：最便宜、反應最快的 Flash-Lite
    "google_model": "gemini-3.1-flash-lite",
    # 準確模式和自動校正用的模型。"pro"＝自動挑你的金鑰能用的最新 Pro 模型（最準，比較慢也比較貴）
    # 也可以填完整名稱，例如 "gemini-3.8-flash"
    "google_model_accurate": "pro",
    # Pro 的額度用完時，同一把金鑰先改用這個（"flash"＝自動挑最新的 Flash），不用馬上換到 Claude
    "google_model_backup": "flash",
    # 你的金鑰不能用上面的模型時，程式會自動挑一個能用的
    # 自動校正：字幕先即時顯示，之後每幾句把那段錄音連同前後文交給準確模式的模型重聽一次，
    # 修正同音字和斷句（字幕會在幾秒後更新）。會多用約 3～4 成的 Google 額度
    "auto_correct": True,
    # 思考程度：minimal 最快。如果你的模型不支援這個設定，改成 "" 即可
    "google_thinking_level": "minimal",

    # ---- Claude（備援）----
    # Claude 不能直接聽聲音，所以先用本機 Whisper 聽寫成文字，再交給 Claude 翻譯
    # 預設用 Opus（翻譯品質好）。想省錢可以改成 claude-sonnet-5-5 或 claude-haiku-5-5
    "claude_model": "claude-opus-5-5",
    "claude_effort": "low",
    # 本機語音辨識模型：tiny / base / small / medium（越大越準但越慢）
    # 第一次使用會自動下載（medium 約 1.5 GB）
    "whisper_model": "medium",
    "whisper_device": "cpu",
    "whisper_compute_type": "int8",
    "whisper_beam_size": 5,      # 越大越準、越慢（1＝最快）
    # 啟動時先在背景載入本機模型，切換到 Claude 或本機備援時才不用等
    "preload_whisper": True,
    # Google 和 Claude 都暫時不能用時，只用電腦上的 Whisper（中文照常顯示，外語只顯示原文）
    "local_fallback": True,

    # ---- 語言 ----
    # 留空 "" ＝自動偵測：講中文就直接顯示中文字幕（繁體），講其他語言就翻成繁體中文。
    # 如果會議一定只講某一種語言，填 ISO 代碼（例如 en、ja、ko）辨識會更準
    "source_language": "",
    "target_language": "繁體中文（台灣用語）",
    # 專有名詞、人名、產品名：辨識和翻譯都會參考
    "glossary": [],
    "meeting_context": "",       # 會議背景，例如「SSD 市場規劃會議，講者是日本人，英文有日式口音」

    # ---- 錄音裝置 ----
    # 留空就用 Windows 預設播放裝置。也可以在字幕視窗按右鍵直接切換
    "device": "",

    # ---- 切句（一般不用改）----
    "vad_threshold_db": -45.0,   # 比這個音量大才算有人講話
    "end_silence_sec": 0.8,      # 停頓多久算一句結束（太短會把句子切碎，辨識變差）
    "max_segment_sec": 10.0,     # 一句最長幾秒，超過就強制切
    "min_speech_sec": 0.35,      # 太短的聲音（咳嗽、雜音）不送出
    "min_segment_sec": 4.0,      # 一句至少幾秒：講話中的小停頓不切開，減少請求次數（免費額度每分鐘次數有限）
    "long_pause_sec": 1.5,       # 停頓超過這麼久，就算不到最短長度也送出
    "segment_style": "quality",  # quality＝長句（一句約 7～15 秒，前後文完整、比較準，字幕晚幾秒）；fast＝短句（比較即時）
    "parallel_requests": 3,

    # ---- 字幕視窗 ----
    "font_family": "Microsoft JhengHei UI",
    "font_size": 20,
    "opacity": 0.85,
    "max_lines": 4,
    "show_original": True,
    # 分享螢幕時，別人看不到這個字幕視窗（Windows 10 2004 以上）
    "hide_from_screen_share": True,
    "window_geometry": "",
    "save_transcript": True,
    "config_version": 7,
}

# 舊版（OpenAI）設定檔留下的欄位，讀取時移除
_OBSOLETE_KEYS = ("api_key", "base_url", "stt_model", "translate_api_key",
                  "translate_base_url", "translate_model")

# --------------------------------------------------------------------------
# 設定檔
# --------------------------------------------------------------------------
class ConfigError(Exception):
    pass


def load_config(path: Path | None = None) -> dict:
    path = path or CONFIG_PATH
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    if path.exists():
        user_cfg = _read_user_config(path)
        cfg.update(user_cfg)
        for k in _OBSOLETE_KEYS:
            cfg.pop(k, None)
        if int(user_cfg.get("config_version", 1)) < 3:
            # 第 3 版起預設自動偵測語言（中文直接顯示，其他語言翻成繁體中文）
            if user_cfg.get("source_language") == "en":
                cfg["source_language"] = ""
        if int(user_cfg.get("config_version", 1)) < 4:
            # 第 4 版起預設用最便宜、反應最快的模型（只換掉舊的預設值，自己改過的不動）
            if cfg.get("google_model") in ("gemini-3.8-flash", "", None):
                cfg["google_model"] = DEFAULT_CONFIG["google_model"]
            if cfg.get("claude_model") in ("claude-opus-5-5", "", None):
                cfg["claude_model"] = DEFAULT_CONFIG["claude_model"]
        if int(user_cfg.get("config_version", 1)) < 5:
            # 第 5 版：句子不要切太碎（只改舊的預設值，自己改過的不動）
            if cfg.get("end_silence_sec") == 0.6:
                cfg["end_silence_sec"] = DEFAULT_CONFIG["end_silence_sec"]
        if int(user_cfg.get("config_version", 1)) < 7:
            # 第 7 版：以準確為優先，全部改用大模型（只換掉舊的預設值，自己改過的不動）
            if cfg.get("recognition_mode") in ("fast", "", None):
                cfg["recognition_mode"] = "accurate"
            if cfg.get("google_model_accurate") in ("gemini-3.8-flash", "", None):
                cfg["google_model_accurate"] = DEFAULT_CONFIG["google_model_accurate"]
            if cfg.get("claude_model") in ("claude-haiku-5-5", "", None):
                cfg["claude_model"] = DEFAULT_CONFIG["claude_model"]
            if cfg.get("whisper_model") in ("small", "", None):
                cfg["whisper_model"] = DEFAULT_CONFIG["whisper_model"]
            if cfg.get("whisper_beam_size") in (1, None):
                cfg["whisper_beam_size"] = DEFAULT_CONFIG["whisper_beam_size"]
        if int(user_cfg.get("config_version", 1)) < DEFAULT_CONFIG["config_version"]:
            cfg["config_version"] = DEFAULT_CONFIG["config_version"]
            save_config(cfg, path)
    else:
        save_config(cfg, path)
        print(f"已建立設定檔：{path}")
    return cfg


CONFIG_NOTICES: list[str] = []  # 啟動時要顯示給使用者看的訊息（例如設定檔被自動修好）
_KEY_RE = r"(?:AIza[\w-]{20,}|sk-ant-[\w-]{10,})"


def _mask_keys(text: str) -> str:
    return re.sub(r"(AIza|sk-ant-)[\w-]+?([\w-]{4})(?![\w-])", r"\1…\2", text)


def _repair_json(text: str) -> str:
    """修正手動編輯時常見的錯誤：全形符號、單引號、金鑰沒加引號、少逗號、多逗號。"""
    t = text.lstrip("\ufeff")
    # 看不見的字元（從網頁或通訊軟體複製金鑰時常夾帶）：零寬字元、BOM、不換行空白
    t = re.sub("[\u200b-\u200f\u2060\ufeff\u202a-\u202e]", "", t)
    t = t.replace("\u00a0", " ").replace("\u2028", "\n").replace("\u2029", "\n")
    for a in "“”＂″":
        t = t.replace(a, '"')
    out, i, n = [], 0, len(t)
    fw = {"，": ",", "：": ":", "［": "[", "］": "]", "｛": "{", "｝": "}", "\u3000": " ", "、": ","}
    while i < n:
        ch = t[i]
        if ch == '"':  # 正常字串：原樣保留
            j = i + 1
            while j < n and t[j] != '"' and t[j] != "\n":
                j += 2 if t[j] == "\\" else 1
            if j < n and t[j] == "\n":  # 少了結尾引號：補在這一行的值後面
                seg = t[i:j].rstrip()
                tail = ""
                while seg and seg[-1] in ",]}":
                    tail = seg[-1] + tail
                    seg = seg[:-1].rstrip()
                out.append(seg + '"' + tail)
                i = j
                continue
            out.append(t[i:j + 1])
            i = j + 1
        elif ch == "'":  # 單引號字串 → 雙引號
            j = t.find("'", i + 1)
            if j == -1 or "\n" in t[i:j]:
                out.append(ch)
                i += 1
            else:
                out.append(json.dumps(t[i + 1:j], ensure_ascii=False))
                i = j + 1
        elif ch in fw:
            out.append(fw[ch])
            i += 1
        else:
            m = re.match(_KEY_RE, t[i:])
            if m:  # 金鑰忘了加引號
                out.append('"' + m.group(0) + '"')
                i += len(m.group(0))
            else:
                out.append(ch)
                i += 1
    t = "".join(out)
    t = re.sub(r'"\s+"', '", "', t)  # 同一行兩把金鑰中間少逗號
    t = re.sub(r'("|\]|\}|\d|true|false|null)([ \t]*\r?\n\s*")', r"\1,\2", t)  # 行尾少逗號
    t = re.sub(r",(\s*[\]}])", r"\1", t)  # 最後一項後面多了逗號
    return t


def _show_hidden(line: str) -> str:
    return re.sub("[\u200b-\u200f\u2060\ufeff\u202a-\u202e\u00a0\u3000]",
                  lambda m: f"⟨隱藏字元 U+{ord(m.group(0)):04X}⟩", line)


def _salvage_config(text: str) -> dict | None:
    """整個檔案修不好時，逐行救回看得懂的設定，並從整個檔案裡找出所有金鑰。"""
    t = _repair_json(text)
    cfg: dict = {}
    for line in t.splitlines():
        line = line.strip().rstrip(",")
        if not line.startswith('"'):
            continue
        try:
            item = json.loads("{" + line + "}")
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict):
            cfg.update(item)
    google = list(dict.fromkeys(re.findall(r"AIza[\w-]{30,}", t)))
    claude = list(dict.fromkeys(re.findall(r"sk-ant-[\w-]{20,}", t)))
    if google:
        cfg["google_api_keys"] = google
    if claude:
        cfg["anthropic_api_keys"] = claude
    return cfg if (google or claude or len(cfg) >= 3) else None


def _read_user_config(path: Path) -> dict:
    raw = path.read_bytes()
    text = None
    for enc in ("utf-8-sig", "cp950", "gbk"):  # 記事本有時會存成 Big5（ANSI）
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = raw.decode("utf-8", errors="replace")
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        err = e
    try:
        fixed = json.loads(_repair_json(text))
        if not isinstance(fixed, dict):
            raise ValueError
    except (json.JSONDecodeError, ValueError):
        fixed = _salvage_config(text)
    if fixed is None:
        lines = text.splitlines()
        bad = lines[err.lineno - 1] if 0 < err.lineno <= len(lines) else ""
        shown = _mask_keys(_show_hidden(bad))
        raise ConfigError(
            f"config.json 格式有錯（第 {err.lineno} 行，第 {err.colno} 個字附近），程式也沒辦法自動修好。\n\n"
            f"第 {err.lineno} 行目前是：\n    {shown.strip()}\n\n"
            "請用記事本打開 config.json 修正這一行。正確的寫法範例：\n"
            '    "google_api_keys": ["AIza第一把金鑰", "AIza第二把金鑰"],\n'
            "  - 每把金鑰前後要有半形雙引號 \"\n"
            "  - 金鑰之間、每一行最後要有半形逗號 ,（整個檔案最後一個設定後面不要逗號）\n"
            "  - 不要用中文輸入法打的引號或逗號（“ ” ，）\n\n"
            "改不好的話：把 config.json 改名成 config.old.json，再執行 start.bat，"
            "程式會建立新的設定檔，再把金鑰貼回去。\n\n"
            f"{path}") from err
    backup = path.with_name(f"config.broken-{dt.datetime.now():%Y%m%d-%H%M%S}.json")
    try:
        backup.write_bytes(raw)
    except OSError:
        pass
    with open(path, "w", encoding="utf-8") as f:
        json.dump(fixed, f, ensure_ascii=False, indent=2)
    msg = (f"config.json 第 {err.lineno} 行附近格式有錯，已經自動修好"
           f"（原本的檔案備份為 {backup.name}）")
    CONFIG_NOTICES.append(msg)
    print(msg)
    return fixed


def save_config(cfg: dict, path: Path | None = None) -> None:
    path = path or CONFIG_PATH
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def use_windows_cert_store() -> None:
    """公司網路常有 SSL 檢查，讓 Python 改用 Windows 的憑證庫，避免連線失敗。"""
    try:
        import truststore

        truststore.inject_into_ssl()
    except Exception:
        pass


# --------------------------------------------------------------------------
# 錄音：抓喇叭或耳機的輸出 (WASAPI loopback)
# --------------------------------------------------------------------------
def list_loopback_devices(pa) -> list[dict]:
    return list(pa.get_loopback_device_info_generator())


def find_loopback_device(pa, pyaudio_mod, hint: str) -> dict:
    loopbacks = list_loopback_devices(pa)
    if not loopbacks:
        raise RuntimeError("找不到可以錄的輸出裝置（WASAPI loopback）。")

    if hint:
        for d in loopbacks:
            if hint.lower() in d["name"].lower():
                return d
        print(f"⚠ 找不到名稱包含「{hint}」的裝置，改用預設播放裝置。")

    wasapi = pa.get_host_api_info_by_type(pyaudio_mod.paWASAPI)
    speakers = pa.get_device_info_by_index(wasapi["defaultOutputDevice"])
    if speakers.get("isLoopbackDevice"):
        return speakers
    for d in loopbacks:
        if speakers["name"] in d["name"]:
            return d
    return loopbacks[0]


def print_devices() -> None:
    import pyaudiowpatch as pyaudio

    pa = pyaudio.PyAudio()
    try:
        wasapi = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
        default_name = pa.get_device_info_by_index(wasapi["defaultOutputDevice"])["name"]
        print("可以錄的輸出裝置（把名稱的一部分填進 config.json 的 \"device\"）：\n")
        for d in list_loopback_devices(pa):
            mark = "  ← Windows 預設" if default_name in d["name"] else ""
            print(f"  • {d['name'].replace(' [Loopback]', '')}{mark}")
    finally:
        pa.terminate()


class LoopbackCapture:
    def __init__(self, device_hint: str, out_q: queue.Queue):
        self.device_hint = device_hint
        self.out_q = out_q
        self.pa = None
        self.stream = None
        self.rate = 0
        self.channels = 0
        self.device_name = ""

    def start(self) -> int:
        import pyaudiowpatch as pyaudio

        self.pa = pyaudio.PyAudio()
        dev = find_loopback_device(self.pa, pyaudio, self.device_hint)
        self.rate = int(dev["defaultSampleRate"])
        self.channels = max(1, int(dev["maxInputChannels"]))
        self.device_name = dev["name"].replace(" [Loopback]", "")
        ch = self.channels

        def callback(in_data, frame_count, time_info, status):
            a = np.frombuffer(in_data, dtype=np.int16).astype(np.float32) / 32768.0
            if ch > 1:
                a = a[: len(a) // ch * ch].reshape(-1, ch).mean(axis=1)
            self.out_q.put((self, a))
            return (None, pyaudio.paContinue)

        self.stream = self.pa.open(
            format=pyaudio.paInt16,
            channels=ch,
            rate=self.rate,
            input=True,
            input_device_index=dev["index"],
            frames_per_buffer=int(self.rate * 0.03),
            stream_callback=callback,
        )
        self.stream.start_stream()
        return self.rate

    def stop(self) -> None:
        try:
            if self.stream:
                self.stream.stop_stream()
                self.stream.close()
        finally:
            if self.pa:
                self.pa.terminate()


# --------------------------------------------------------------------------
# 切句：用音量偵測講話和停頓
# --------------------------------------------------------------------------
class Segmenter:
    FRAME_SEC = 0.03

    def __init__(self, rate: int, cfg: dict, on_segment):
        self.rate = rate
        self.frame_len = max(1, int(rate * self.FRAME_SEC))
        self.fd = self.frame_len / rate
        self.cfg = cfg
        self.thr_db = float(cfg["vad_threshold_db"])
        self.min_speech = float(cfg["min_speech_sec"])
        self.apply_style()
        self.on_segment = on_segment

        self.lock = threading.Lock()
        self.buf = np.zeros(0, np.float32)
        self.preroll: collections.deque = collections.deque(maxlen=int(0.3 / self.fd) + 1)
        self.frames: list[tuple[np.ndarray, float, bool]] = []
        self.speaking = False
        self.silence = 0.0
        # 背景噪音：最近 10 秒裡較安靜的音量
        self.recent_db: collections.deque = collections.deque(maxlen=int(10 / self.fd))
        self.noise_db = -90.0
        self.last_db = -100.0
        self._n = 0

    def apply_style(self) -> None:
        """依「長句／短句」設定決定一句切多長（右鍵選單切換後，下一句就生效）。"""
        cfg = self.cfg
        self.end_sil = float(cfg["end_silence_sec"])
        self.max_len = float(cfg["max_segment_sec"])
        self.min_seg = float(cfg.get("min_segment_sec", 4.0))
        self.long_pause = max(self.end_sil, float(cfg.get("long_pause_sec", 1.5)))
        if cfg.get("segment_style", "quality") == "quality":
            # 長句：一次給模型完整的一兩句話，聽寫和翻譯都比較準，請求次數也比較少
            self.max_len = max(self.max_len, 15.0)
            self.min_seg = max(self.min_seg, 7.0)
            self.long_pause = max(self.long_pause, 2.0)

    @staticmethod
    def _db(f: np.ndarray) -> float:
        rms = float(np.sqrt(np.mean(f * f))) if len(f) else 0.0
        return max(-100.0, 20.0 * np.log10(rms + 1e-10))

    def threshold(self) -> float:
        # 背景噪音大時門檻跟著提高，但最多到 -30 dB，正常講話音量一定抓得到
        floor = max(-60.0, min(self.thr_db, self.noise_db + 15.0))  # 整體很小聲時門檻跟著降低
        return max(floor, min(self.noise_db + 12.0, -30.0))

    def feed(self, samples: np.ndarray) -> None:
        with self.lock:
            self.buf = np.concatenate([self.buf, samples.astype(np.float32, copy=False)])
            n = len(self.buf) // self.frame_len
            for i in range(n):
                self._frame(self.buf[i * self.frame_len:(i + 1) * self.frame_len])
            self.buf = self.buf[n * self.frame_len:]

    def flush(self) -> None:
        """聲音完全停止時（沒有播放就沒有資料進來），把講到一半的句子送出。"""
        with self.lock:
            if self.speaking:
                self._finish()

    def _frame(self, f: np.ndarray) -> None:
        db = self._db(f)
        self.recent_db.append(db)
        self._n += 1
        if self._n % 10 == 0:
            target = float(np.percentile(self.recent_db, 5))
            if target < self.noise_db:
                self.noise_db = target            # 變安靜：立刻跟上
            else:                                 # 變吵：慢慢上升（約每秒 3 dB）
                self.noise_db += min(target - self.noise_db, 30 * self.fd)

        self.last_db = db
        is_speech = db > self.threshold()
        if not self.speaking:
            if not is_speech:
                self.preroll.append((f, db, False))
                return
            self.speaking = True
            self.frames = list(self.preroll)
            self.preroll.clear()
            self.silence = 0.0

        self.frames.append((f, db, is_speech))
        if is_speech:
            self.silence = 0.0
        else:
            self.silence += self.fd

        spoken = len(self.frames) * self.fd - self.silence
        if self.silence >= self.end_sil and (spoken >= self.min_seg or self.silence >= self.long_pause):
            self._finish()
        elif len(self.frames) * self.fd >= self.max_len:
            self._force_cut()

    def _finish(self) -> None:
        # 保留句尾 0.2 秒的停頓就好
        keep_tail = int(0.2 / self.fd)
        trailing = 0
        for _, _, sp in reversed(self.frames):
            if sp:
                break
            trailing += 1
        cut = max(0, trailing - keep_tail)
        frames = self.frames[: len(self.frames) - cut] if cut else self.frames
        self._emit(frames)
        self.frames = []
        self.speaking = False
        self.silence = 0.0

    def _force_cut(self) -> None:
        # 太長了：在最後 2 秒裡找最安靜的地方切開
        n = len(self.frames)
        look = min(int(2.0 / self.fd), n - 1)
        start = n - look
        idx = min(range(start, n), key=lambda i: self.frames[i][1])
        head, tail = self.frames[: idx + 1], self.frames[idx + 1:]
        self._emit(head)
        self.frames = tail
        # 剩下的部分接著當下一句的開頭，句尾停頓的時間照算
        trailing = 0
        for _, _, sp in reversed(tail):
            if sp:
                break
            trailing += 1
        self.silence = trailing * self.fd

    def _emit(self, frames) -> None:
        speech_sec = sum(self.fd for _, _, sp in frames if sp)
        if speech_sec < self.min_speech:
            return
        audio = np.concatenate([f for f, _, _ in frames])
        try:
            self.on_segment(audio, self.rate)
        except Exception as e:  # 不讓錄音執行緒因為下游錯誤而停掉
            print("segment handler error:", e, file=sys.stderr)


_FIR_CACHE: dict = {}


def _lowpass_fir(rate: int, cutoff: float = 7600.0, taps: int = 101) -> np.ndarray:
    """抗混疊低通濾波器（windowed-sinc）。"""
    key = (rate, cutoff, taps)
    if key not in _FIR_CACHE:
        n = np.arange(taps) - (taps - 1) / 2
        h = np.sinc(2 * cutoff / rate * n) * np.hamming(taps)
        _FIR_CACHE[key] = (h / h.sum()).astype(np.float32)
    return _FIR_CACHE[key]


def resample_16k(audio: np.ndarray, rate: int) -> np.ndarray:
    audio = np.asarray(audio, dtype=np.float32)
    if rate != 16000 and len(audio) > 1:
        if rate > 16000:
            # 先濾掉 8 kHz 以上的聲音再降取樣，否則高頻會折回來變成雜音，
            # 讓「ㄘㄙㄑㄒ」這類子音聽起來模糊，辨識率變差
            audio = np.convolve(audio, _lowpass_fir(rate), mode="same")
        if rate % 16000 == 0:
            audio = audio[:: rate // 16000]
        else:
            n_out = max(1, int(len(audio) * 16000 / rate))
            x = np.linspace(0, len(audio) - 1, n_out)
            audio = np.interp(x, np.arange(len(audio)), audio)
    audio = np.asarray(audio, dtype=np.float32)
    peak = float(np.max(np.abs(audio))) if len(audio) else 0.0
    if peak > 1e-4:
        audio = audio * min(10.0, 0.8 / peak)  # 音量太小時放大，最多 10 倍
    return np.clip(audio, -1, 1).astype(np.float32)


def wav_bytes(audio16k: np.ndarray) -> bytes:
    pcm = (audio16k * 32767).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


# --------------------------------------------------------------------------
# 辨識 + 翻譯：Google（主要）→ Claude（備援），自動切換
# --------------------------------------------------------------------------
# 語音辨識模型在雜音、靜音時常會「幻聽」出的固定句子
_HALLUCINATION_SUBSTR = [
    "amara.org", "字幕由", "字幕提供", "字幕志愿者", "字幕志願者", "請不吝點贊",
    "请不吝点赞", "訂閱", "订阅", "明镜与点点", "thanks for watching",
    "thank you for watching", "please subscribe", "ご視聴ありがとう",
]


def is_hallucination(text: str, prompt: str = "") -> bool:
    t = text.strip().lower()
    if not re.search(r"\w", t):
        return True
    if any(s in t for s in _HALLUCINATION_SUBSTR):
        return True
    # 模型把提示詞原封不動吐回來
    if prompt and len(t) > 15 and t in prompt.lower():
        return True
    return False


class ProviderError(Exception):
    """block_sec：這個服務要暫停多久再試；0 表示只有這一句失敗。"""

    def __init__(self, message: str, block_sec: float = 0.0, detail: str = ""):
        super().__init__(message)
        self.message = message
        self.block_sec = block_sec
        self.detail = detail or message


_cc = None
_cc_lock = threading.Lock()


def to_traditional(text: str) -> str:
    """簡體轉繁體（台灣用語）。沒裝 opencc 就原樣回傳。"""
    global _cc
    if not text:
        return text
    with _cc_lock:
        if _cc is None:
            try:
                from opencc import OpenCC

                _cc = OpenCC("s2twp")
            except Exception:
                _cc = False
    return _cc.convert(text) if _cc else text


def wants_traditional(cfg: dict) -> bool:
    t = cfg.get("target_language", "")
    return "繁" in t or "台灣" in t or "臺灣" in t


def is_chinese(lang: str) -> bool:
    lang = (lang or "").lower()
    return lang.startswith("zh") or lang in ("yue", "cmn", "chinese", "mandarin", "cantonese") or any(
        w in lang for w in ("中文", "國語", "国语", "普通話", "普通话", "華語", "华语", "漢語", "汉语", "粵語", "粤语"))


def is_network_error(e: BaseException) -> bool:
    """連線被切斷、逾時、DNS 等網路問題（通常一下子就好）。"""
    names = " ".join(c.__name__ for c in type(e).__mro__)
    return isinstance(e, (ConnectionError, TimeoutError)) or any(
        k in names for k in ("Timeout", "ConnectError", "NetworkError", "ProtocolError",
                             "TransportError", "RemoteDisconnected", "ConnectionError"))


SESSION = 10 ** 9          # 這次執行都不再用（例如金鑰錯誤）
DAILY_RETRY_SEC = 30 * 60  # 每日額度用完：每 30 分鐘自動再試一次


def translator_rules(cfg: dict) -> str:
    target = cfg["target_language"]
    lines = [
        f"你是會議即時口譯員，負責翻譯成{target}。",
        "規則：",
        "- 只輸出要求的內容，不要解釋、不要加引號或前綴。",
        "- 語音辨識可能有錯字或斷句不完整，請依上下文推測原意，翻得自然、口語、簡潔。",
        "- 人名、公司名、產品名可保留原文。",
        f"- 如果原文已經是中文，直接整理成{target}。",
    ]
    if cfg.get("glossary"):
        lines.append("專有名詞（照這個寫法）：" + "、".join(cfg["glossary"]))
    lines += context_rules(cfg)
    return "\n".join(lines)


def context_rules(cfg: dict) -> list[str]:
    """會議背景：讓模型在聽不清楚（口音、雜音）時，往這個主題的用語去判斷。"""
    ctx = str(cfg.get("meeting_context") or "").strip()
    if not ctx:
        return []
    return [
        f"會議背景：{ctx[:600]}",
        "- 這是背景資料，不是要翻譯的內容，不要把它輸出。",
        "- 講者可能有口音或發音不標準。聽不清楚、或聽起來像不合理的詞時，"
        "優先判斷成這個主題常用的專業術語、產品名、公司名和縮寫，再依上下文選最合理的意思。",
        "- 專業術語用台灣業界習慣的說法；業界通常直接講英文的縮寫和術語就保留英文。",
        "- 數字、年份、百分比、金額、單位要特別仔細聽，照實寫出來，不要省略。",
    ]


def history_text(history: list[tuple[str, str]]) -> str:
    if not history:
        return ""
    return "前面的對話（只供參考上下文，不要翻譯）：\n" + "\n".join(
        f"- {o} → {t}" for o, t in history)


class Segment:
    def __init__(self, audio: np.ndarray, rate: int):
        self.audio16k = resample_16k(audio, rate)
        self._wav: bytes | None = None

    @property
    def wav(self) -> bytes:
        if self._wav is None:
            self._wav = wav_bytes(self.audio16k)
        return self._wav


# ---- Google Gemini：一次完成聽寫＋翻譯 ---------------------------------------
SEP = "==="


def parse_dual(text: str) -> tuple[str, str, bool]:
    """模型輸出「原文 / === / 譯文」；回傳 (原文, 譯文, 是否已出現分隔線)。"""
    lines = text.split("\n")
    for i, line in enumerate(lines):
        if line.strip() == SEP:
            orig = "\n".join(lines[:i]).strip()
            trans = "\n".join(lines[i + 1:]).strip()
            return orig, trans, True
    return text.strip(), "", False


_BLOCK_NAMES = {"RECITATION": "內容有著作權", "SAFETY": "安全過濾", "PROHIBITED_CONTENT": "內容過濾",
                "BLOCKLIST": "內容過濾", "SPII": "個人資料過濾", "OTHER": "其他原因"}


def _blocked_reason(chunk) -> str:
    """Google 擋掉回覆的原因（RECITATION＝內容有著作權、SAFETY＝安全過濾…）；沒擋就回傳空字串。"""
    try:
        pf = getattr(chunk, "prompt_feedback", None)
        if pf is not None and getattr(pf, "block_reason", None):
            return str(getattr(pf.block_reason, "name", pf.block_reason))
        for c in getattr(chunk, "candidates", None) or []:
            fr = getattr(c, "finish_reason", None)
            name = str(getattr(fr, "name", fr or ""))
            if name and name not in ("STOP", "MAX_TOKENS", "FINISH_REASON_UNSPECIFIED", "None"):
                return name
    except Exception:
        pass
    return ""


def _chunk_text(chunk) -> str:
    """取出文字（被擋掉的回覆沒有內容，不要讓它出錯）。"""
    try:
        return chunk.text or ""
    except Exception:
        return ""


def parse_gemini(text: str, cfg: dict, subs_only: bool = False) -> tuple[str, str, str, bool]:
    """
    解析「LANG: xx / 原文 / === / 譯文」。
    回傳 (語言, 原文, 字幕, 是否完整)。中文：原文留空，字幕就是聽寫的中文（繁體）。
    """
    t = text.lstrip()
    lang = ""
    m = re.match(r"LANG\s*[:：]\s*([^\s,，;；]+)[^\n]*(\n|$)", t)
    if m:
        lang = m.group(1).lower()
        t = t[m.end():]
    elif t.upper().startswith("LANG") and "\n" not in t:
        return "", "", "", False  # 語言標記還沒收完
    if subs_only:  # 只有字幕，沒有原文
        sub = t.strip()
        return lang, "", to_traditional(sub) if wants_traditional(cfg) else sub, bool(sub)
    orig, trans, has_sep = parse_dual(t)
    if is_chinese(lang):
        return lang, "", to_traditional(orig) if wants_traditional(cfg) else orig, True
    if wants_traditional(cfg):
        trans = to_traditional(trans)
    return lang, orig, trans, has_sep


MODEL_TIERS = {"pro": ["pro", "flash", "lite"], "flash": ["flash", "pro", "lite"],
               "lite": ["lite", "flash", "pro"]}
FALLBACK_MODEL = {"pro": "gemini-3.8-flash", "flash": "gemini-3.8-flash", "lite": "gemini-3.1-flash-lite"}


def claude_short(model: str) -> str:
    for k, v in (("opus", "Opus"), ("sonnet", "Sonnet"), ("haiku", "Haiku"), ("fable", "Fable")):
        if k in model:
            return v
    return model


def model_tier(name: str) -> str:
    n = name.lower()
    return "lite" if "lite" in n else "pro" if "pro" in n else "flash"


def is_auto_model(name: str) -> bool:
    return name.strip().lower() in ("pro", "flash", "flash-lite", "lite")


class GoogleProvider:
    group = "google"

    def __init__(self, cfg: dict, api_key: str, label: str = "Google"):
        self.cfg = cfg
        self.api_key = api_key
        self.key = f"google:{label}"
        self.label = label
        self._client = None
        # 「pro」「flash」「flash-lite」＝自動挑這把金鑰能用的最新一個
        self.models = {"fast": cfg.get("google_model") or "flash-lite",
                       "accurate": cfg.get("google_model_accurate") or cfg.get("google_model") or "pro",
                       "backup": cfg.get("google_model_backup") or "flash"}
        self.checked: set[str] = set()
        self.bad_models: set[str] = set()  # 這把金鑰確認不能用的模型（找不到、已停用）
        self.corr_bad: set[str] = set()    # 只有自動校正不能用的模型
        self.quota_at: dict[str, float] = {}     # 每個模型上次回報額度用完的時間
        self.quota_block: dict[str, float] = {}  # 每個模型上次因為額度暫停了多久
        self.no_safety: set[str] = set()
        self.stats: dict = {}
        self.subs_only_until = 0.0  # 不接受安全過濾設定的模型
        self._last_busy: dict[str, float] = {}  # 每個模型上次回應「暫時太忙」的時間
        self.corr_models: dict[str, str] = {}
        self.want_tier = {slot: model_tier(name) for slot, name in self.models.items()}
        self.notify = None  # Router 會設定，用來在字幕視窗顯示訊息
        self.model_block: dict[str, float] = {}  # 某個模型額度用完時，暫停到什麼時候
        self.base_thinking = cfg.get("google_thinking_level") or ""
        self.thinking: dict[str, str] = {}  # 每個模型實際用的思考程度（不支援時自動調整）
        self.last_model = ""
        self._model_names: tuple[float, list[str]] | None = None  # 這把金鑰可用的模型（快取 10 分鐘）

    @property
    def mode(self) -> str:
        return "accurate" if self.cfg.get("recognition_mode") == "accurate" else "fast"

    @property
    def model(self) -> str:
        return self.models[self.mode]

    def configured(self) -> bool:
        return bool(self.api_key)

    def client(self):
        if self._client is None:
            from google import genai
            from google.genai import types

            opts = types.HttpOptions(timeout=25_000)
            if self.cfg.get("google_base_url"):  # 測試或公司代理伺服器用
                opts.base_url = self.cfg["google_base_url"]
            self._client = genai.Client(api_key=self.api_key, http_options=opts)
        return self._client

    def _available_models(self) -> list[str]:
        """這把金鑰列得出來的 Gemini 文字模型（快取 10 分鐘）；查不到就回傳常見的預設名稱。"""
        try:
            if self._model_names is None or time.time() - self._model_names[0] > 600:
                found = []
                for m in self.client().models.list():
                    name = (m.name or "").split("/")[-1]
                    actions = getattr(m, "supported_actions", None) or []
                    if actions and "generateContent" not in actions:
                        continue
                    if not name.startswith("gemini-") or re.search(
                            r"tts|image|live|audio|embed|exp|computer|robotics|latest|customtools", name):
                        continue
                    if "flash" in name or "pro" in name:
                        found.append(name)
                self._model_names = (time.time(), found)
            if self._model_names[1]:
                return list(self._model_names[1])
        except Exception:
            self._model_names = (time.time() - 540, [])  # 1 分鐘後再查，不要每一句都卡在這裡
        return list(dict.fromkeys(FALLBACK_MODEL.values()))

    def _candidates(self, tier: str, bad: set | None = None) -> list[str]:
        """依偏好排好的候選模型：同一級優先（pro → flash → lite），同一級裡版本新的優先。
        已經確認不能用的模型會排除。"""
        order = MODEL_TIERS.get(tier, MODEL_TIERS["flash"])

        def rank(n):
            v = re.match(r"gemini-(\d+(?:\.\d+)?)", n)
            return (-order.index(model_tier(n)), float(v.group(1)) if v else 0.0, "preview" not in n)

        bad = self.bad_models if bad is None else bad
        names = [n for n in self._available_models() if n not in bad]
        return sorted(names, key=rank, reverse=True)

    def _pick_available_model(self, tier: str = "flash") -> str | None:
        c = self._candidates(tier)
        return c[0] if c else None

    def _resolved(self, slot: str, corr: bool = False) -> str:
        # 自動校正有自己的「不能用的模型」清單：校正專用的設定出錯時，不會影響即時字幕
        bad = (self.bad_models | self.corr_bad) if corr else self.bad_models
        name = (self.corr_models.get(slot) if corr else None) or self.models[slot]
        if corr and name in bad:
            name = self.models[slot]
        if not is_auto_model(name) and name not in bad:
            return name
        c = self._candidates(self.want_tier[slot], bad)
        if c:
            (self.corr_models if corr else self.models)[slot] = c[0]  # 記住，之後不用再查
            return c[0]
        raise ProviderError("Google 找不到可以用的模型", SESSION)

    def _chain(self, mode: str, corr: bool = False) -> list[tuple[str, str]]:
        """這一句要用的模型（第一個），和額度用完時可以改用的備用模型。"""
        # 準確：Pro → Flash → Flash-Lite；快速：Flash-Lite → Flash（只在額度用完或暫時異常時才往下）
        slots = ["accurate", "backup", "fast"] if mode == "accurate" else ["fast", "backup"]
        chain: list[tuple[str, str]] = []
        for slot in slots:
            try:
                m = self._resolved(slot, corr)
            except ProviderError:
                if not chain and slot == slots[-1]:
                    raise
                continue
            if m not in [x[1] for x in chain]:
                chain.append((slot, m))
        now = time.time()
        usable = [x for x in chain if self.model_block.get(x[1], 0) <= now]
        if not usable:
            wait = min(self.model_block[m] for _, m in chain) - now
            raise ProviderError("Google 額度用完", max(10.0, wait))
        return usable

    def _thinking(self, model: str) -> str:
        return self.thinking.get(model, self.base_thinking)

    def _lower_thinking(self, model: str) -> bool:
        """模型不支援這個思考程度（例如 Pro 不支援 minimal）：改用低一級，再不行就不設定。"""
        cur = self._thinking(model)
        if not cur:
            return False
        self.thinking[model] = "low" if cur.lower() == "minimal" else ""
        return True

    def _config(self, model: str, **kw):
        from google.genai import types

        if model not in self.no_safety:
            kw.setdefault("safety_settings", [
                types.SafetySetting(category=c, threshold="BLOCK_NONE") for c in (
                    "HARM_CATEGORY_HARASSMENT", "HARM_CATEGORY_HATE_SPEECH",
                    "HARM_CATEGORY_SEXUALLY_EXPLICIT", "HARM_CATEGORY_DANGEROUS_CONTENT")])
        config = types.GenerateContentConfig(**kw)
        t = self._thinking(model)
        if t:
            config.thinking_config = types.ThinkingConfig(thinking_level=t)
        return config

    @staticmethod
    def _model_unusable(code: int, msg: str) -> bool:
        """這個錯誤是不是「這個模型不能用」（找不到、已停用、不開放給這把金鑰）。"""
        m = msg.lower()
        if code in (404, 410):  # 找不到、已下架
            return True
        return code in (400, 403) and "model" in m and any(w in m for w in (
            "not found", "not supported", "unsupported", "no longer", "not available",
            "does not exist", "deprecated", "discontinued", "permission", "access"))

    def _recover(self, e, slot: str, model: str, chain: list, corr: bool = False) -> bool:
        """自動處理常見錯誤；回傳 True 表示已經改好設定，可以重試。"""
        code = e.code or 0
        msg = f"{e.message or ''} {e.details}"
        # 不接受安全過濾設定：拿掉再試
        if code == 400 and re.search(r"safety|harm_?category|threshold", msg, re.I) and model not in self.no_safety:
            self.no_safety.add(model)
            return True
        # 思考程度不支援（例如 Pro 不支援 minimal）：先降低思考程度，不要誤判成模型不能用
        if code == 400 and "think" in msg.lower() and self._lower_thinking(model):
            return True
        if self._model_unusable(code, msg):
            # 只停用這個模型，不停用整把金鑰：改用下一個能用的（其他 Pro → Flash → Flash-Lite）
            (self.corr_bad if corr else self.bad_models).add(model)
            try:
                nxt = self._resolved(slot, corr)
            except ProviderError:
                nxt = None
            if nxt and corr:
                return True
            if nxt:
                if self.notify:
                    self.notify(("notice", f"{self.label}：{model} 不能用，已自動改用 {nxt}"))
                    self.notify(("errlog", f"[{self.label}] {model} 不能用，改用 {nxt}\n{code} {msg}"))
                return True
            return False
        if code == 400 and self._lower_thinking(model):
            return True
        if code in (500, 502, 503, 504) or "UNAVAILABLE" in msg or "overloaded" in msg.lower():
            # Google 暫時太忙：先等一下用同一個模型再試；又失敗就暫時改用其他模型，不要馬上換到 Claude
            now = time.time()
            last = self._last_busy.get(model, 0.0)
            self._last_busy[model] = now
            if now - last > 15:
                time.sleep(1.0)
                return True
            if len(chain) > 1:
                self.model_block[model] = now + 20
                return True
            return False
        if code == 429 or "RESOURCE_EXHAUSTED" in msg:
            now = time.time()
            block = self.classify(e).block_sec
            prev = self.quota_block.get(model, 0.0)
            if re.search(r"limit\W{1,3}0\b", msg):
                block = max(block, 6 * 3600)  # 這把金鑰對這個模型完全沒有額度（常見：免費方案沒有 Pro）
            elif prev and now - self.quota_at.get(model, 0.0) < prev + 120:
                block = max(block, min(prev * 2, 1800))  # 一恢復又用完：暫停久一點，不要每分鐘都白試一次
            self.quota_at[model] = now
            self.quota_block[model] = block
            self.stats["quota"] = self.stats.get("quota", 0) + 1
            self.stats["last_quota"] = model
            if len(chain) > 1:
                # Google 的額度是每個模型分開算：Pro 用完就先改用 Flash，不用換到 Claude
                self.model_block[model] = now + block
                return True
        return False

    def corr_headroom(self) -> bool:
        """自動校正會不會搶走即時字幕的額度。
        只有「即時字幕只剩最後一個模型可用，而且最近才有模型額度用完」時才需要暫停校正；
        例如 Pro 沒額度、但 Flash 正常，校正就照常用 Flash。"""
        try:
            usable = self._chain(self.mode)
        except ProviderError:
            return False
        now = time.time()
        return len(usable) >= 2 or not any(now - t < 120 for t in self.quota_at.values())

    def _system_prompt(self, subs_only: bool = False) -> str:
        target = self.cfg["target_language"]
        forced = self.cfg.get("source_language")
        if subs_only:
            return translator_rules(self.cfg) + (
                "\n\n你會收到一段錄音。不要逐字聽寫原文。輸出格式必須完全如下：\n"
                "第 1 行：LANG: 錄音語言的 ISO 代碼（例如 en、ja、ko、zh）\n"
                f"接著：這段錄音的{target}字幕（外語就翻譯成{target}；中文就用自己的話整理成通順的字幕，意思不變）\n"
                "如果錄音裡沒有人聲、只有雜音或聽不清楚，只輸出：[無]"
            )
        return translator_rules(self.cfg) + (
            "\n\n你會收到一段會議錄音。輸出格式必須完全如下：\n"
            "第 1 行：LANG: 錄音語言的 ISO 代碼（例如 en、ja、ko、zh）\n"
            + (f"（這場會議講的是 {forced}）\n" if forced else "（請自己判斷錄音語言）\n")
            + "接著：照錄音逐字聽寫原文（用原本的語言，不要翻譯）\n"
            f"接著：單獨一行 {SEP}\n"
            f"接著：{target}譯文\n"
            f"如果錄音是中文（國語、普通話、粵語都算）：第 1 行寫 LANG: zh，"
            f"接著只輸出用{target}逐字聽寫的內容，不要輸出 {SEP} 和譯文。\n"
            "中文聽寫要點：用台灣常用詞彙和全形標點；同音字要依上下文和前面的對話選對的字；"
            "人名、產品名優先用專有名詞清單裡的寫法；聽不清楚的字依語意補成最合理的詞，不要輸出拼音或怪字。\n"
            "中英夾雜（以中文為主、夾雜英文單字或片語，例如「這個 project 的 deadline 是下週」）也算中文："
            "照實聽寫，英文單字保留英文原文，不要翻成中文，也不要改寫。\n"
            "以外語為主、只夾雜少量中文的句子，才當外語處理並翻譯。\n"
            "如果錄音裡沒有人聲、只有雜音或聽不清楚，只輸出：[無]"
        )

    def process(self, seg: Segment, history, on_update) -> tuple[str, str]:
        from google.genai import errors, types

        prompt = ""
        h = history_text(history)
        if h:
            prompt += h + "\n"
        prompt += "請依格式聽寫並翻譯這段錄音。"

        net_retry = True
        # True：不逐字聽寫，只輸出字幕（避開 Google 的著作權過濾）。被擋過之後 5 分鐘內都直接這樣做，省一次請求
        subs_only = time.time() < self.subs_only_until
        blocked = ""
        for attempt in range(10):
            chain = self._chain(self.mode)
            slot, model = chain[0]
            config = self._config(model, system_instruction=self._system_prompt(subs_only))
            text = ""
            blocked = ""
            try:
                stream = self.client().models.generate_content_stream(
                    model=model,
                    contents=[types.Part.from_bytes(data=seg.wav, mime_type="audio/wav"),
                              prompt if not subs_only else (h + "\n" if h else "") + "請直接輸出這段錄音的字幕。"],
                    config=config,
                )
                for chunk in stream:
                    blocked = blocked or _blocked_reason(chunk)
                    piece = _chunk_text(chunk)
                    if not piece:
                        continue
                    text += piece
                    if not text.lstrip().startswith("[無"):
                        _lang, orig, sub, _ = parse_gemini(text, self.cfg, subs_only)
                        on_update(orig, sub)
                self.last_model = model
                if blocked and not subs_only:
                    _lang, orig, sub, done = parse_gemini(text, self.cfg)
                    if not (done and sub):
                        # Google 不肯逐字輸出（新聞、影片常見：內容有著作權）→ 改成只要字幕
                        subs_only = True
                        if not self.subs_only_until and self.notify:
                            self.notify(("notice", "Google 不肯逐字聽寫這段內容（可能有著作權），改成只顯示翻譯"))
                        self.subs_only_until = time.time() + 300
                        self.stats["blocked"] = self.stats.get("blocked", 0) + 1
                        self.stats["last_blocked"] = blocked
                        on_update("", "")
                        continue
                break
            except errors.APIError as e:
                if not text and self._recover(e, slot, model, chain):
                    continue
                raise self.classify(e) from e
            except Exception as e:
                # 網路斷一下（連線被切斷、逾時）：等一秒重試一次，不要馬上停用這把金鑰
                if net_retry and is_network_error(e):
                    net_retry = False
                    on_update("", "")
                    time.sleep(1.0)
                    continue
                raise self.classify(e) from e

        if text.strip().startswith("[無"):
            return "", ""
        lang, orig, sub, complete = parse_gemini(text, self.cfg, subs_only)
        if not complete and not sub:  # 格式不對時，至少把內容當字幕顯示
            orig, sub = "", orig
        if not orig and not sub and blocked:
            # 連只要字幕都被擋：讓使用者看到原因（不要默默沒有字幕），改用下一個服務
            raise ProviderError(f"Google 拒絕輸出這句（{_BLOCK_NAMES.get(blocked, blocked)}）", 0)
        return orig, sub

    def correct(self, segs: list, drafts: list[str], context: str) -> list[dict] | None:
        """把連續幾句的錄音一起重聽，回傳每句校正後的 {lang, text, translation}。"""
        from google.genai import errors, types

        n = len(segs)
        target = self.cfg["target_language"]
        system = (
            f"你是會議逐字稿校對員。你會收到 {n} 段連續的會議錄音片段（依時間順序，前後相連）。\n"
            "請把每一段都重新仔細聽寫，利用前後片段和前面的對話修正同音字、斷句、漏字和專有名詞。\n"
            f"輸出 JSON：segments 陣列，長度必須剛好是 {n}，順序和片段一一對應。每一段：\n"
            "- lang：這一段的語言代碼（en、ja、zh…）。中英夾雜但以中文為主算 zh\n"
            "- text：逐字聽寫。中文用台灣常用詞彙、繁體字和全形標點；中英夾雜時英文單字保留英文\n"
            f"- translation：如果這一段不是中文，翻成{target}；是中文就給空字串\n"
            "沒有人聲的片段 text 給空字串。多人同時講話時，以最清楚、最主要的說話者為準，不要把兩個人的話混成一句。"
        )
        if self.cfg.get("glossary"):
            system += "\n專有名詞（照這個寫法）：" + "、".join(self.cfg["glossary"])
        if context_rules(self.cfg):
            system += "\n" + "\n".join(context_rules(self.cfg))
        contents: list = []
        for i, seg in enumerate(segs, 1):
            contents += [f"片段 {i}：", types.Part.from_bytes(data=seg.wav, mime_type="audio/wav")]
        prompt = ""
        if context:
            prompt += f"前面的對話（只供參考，不要輸出）：\n{context}\n\n"
        prompt += "即時字幕的初稿（可能有錯，只供參考）：\n" + "\n".join(
            f"{i}. {d}" for i, d in enumerate(drafts, 1))
        contents.append(prompt)
        schema = {
            "type": "object",
            "properties": {"segments": {"type": "array", "items": {
                "type": "object",
                "properties": {"lang": {"type": "string"}, "text": {"type": "string"},
                               "translation": {"type": "string"}},
                "required": ["lang", "text", "translation"]}}},
            "required": ["segments"],
        }

        resp = None
        net_retry = True
        for attempt in range(10):
            chain = self._chain("accurate", corr=True)
            slot, model = chain[0]
            config = self._config(model, system_instruction=system,
                                  response_mime_type="application/json",
                                  response_json_schema=schema)
            try:
                resp = self.client().models.generate_content(
                    model=model, contents=contents, config=config)
                break
            except errors.APIError as e:
                if self._recover(e, slot, model, chain, corr=True):
                    continue
                raise self.classify(e) from e
            except Exception as e:
                if net_retry and is_network_error(e):
                    net_retry = False
                    time.sleep(1.0)
                    continue
                raise self.classify(e) from e
        if resp is None:
            return None
        try:
            items = json.loads(resp.text or "{}").get("segments") or []
        except Exception:
            return None
        if len(items) != n:
            return None  # 對不上就不要亂改
        return items

    @staticmethod
    def classify(e: Exception) -> ProviderError:
        from google.genai import errors

        if isinstance(e, errors.APIError):
            code = e.code or 0
            detail = f"{e.status} {e.message or ''} {e.details}"
            if code == 429 or "RESOURCE_EXHAUSTED" in detail:
                if re.search(r"per ?day|PerDay", detail, re.I):
                    return ProviderError("Google 今日額度用完", DAILY_RETRY_SEC)
                m = re.search(r"retryDelay\W+(\d+(?:\.\d+)?)s", detail)
                wait = float(m.group(1)) if m else 60.0
                return ProviderError("Google 每分鐘額度用完", max(10.0, wait))
            if code in (401, 403) or "API_KEY_INVALID" in detail or "API key not valid" in detail:
                return ProviderError("Google API 金鑰錯誤或沒有權限", SESSION)
            if code == 404:
                return ProviderError(f"Google 找不到模型：{e.message or ''}"[:160], SESSION, detail)
            if code == 400:
                return ProviderError(f"Google 設定錯誤：{e.message or detail}"[:160], SESSION, detail)
            if code >= 500:
                return ProviderError(f"Google 服務暫時異常（{code}）", 15)
            return ProviderError(f"Google 錯誤 {code}：{e.message}"[:160], 30)
        return ProviderError(f"連不上 Google（{type(e).__name__}）", 15 if is_network_error(e) else 30)


# ---- Claude：本機 Whisper 聽寫 → Claude 翻譯 ---------------------------------
class LocalWhisper:
    def __init__(self, cfg: dict, notify):
        self.cfg = cfg
        self.notify = notify
        self.model = None
        self.load_lock = threading.Lock()
        self.run_lock = threading.Lock()
        self.error: str | None = None
        self.loading = False
        self.beam = max(1, int(cfg.get("whisper_beam_size", 5)))
        self.rtf: float | None = None
        self.rtf_n = 0
        self.slow_warned = False
        self.waiting = 0
        self._wait_lock = threading.Lock()

    def ready_model(self):
        """字幕請求用：模型還在下載或載入時立刻回報，不排隊等（否則所有字幕都會卡住）。"""
        if self.model is not None:
            return self.model
        if self.error:
            raise ProviderError(self.error, SESSION)
        if not self.loading:
            self.loading = True
            threading.Thread(target=self._bg_load, daemon=True).start()
        # 不停用（block 0）：模型一載入好，下一句就能馬上用
        raise ProviderError("本機語音模型還在下載或載入中，暫時不能用備援", 0)

    def _bg_load(self):
        try:
            self.load()
        except ProviderError:
            pass

    def load(self):
        self.loading = True
        with self.load_lock:
            if self.model is not None:
                return self.model
            if self.error:
                raise ProviderError(self.error, SESSION)
            try:
                from faster_whisper import WhisperModel
            except Exception as e:
                self.error = f"沒有安裝本機語音辨識（faster-whisper）：{e}"
                raise ProviderError(self.error, SESSION)
            MODELS_DIR.mkdir(parents=True, exist_ok=True)
            self.notify("正在載入本機語音模型（第一次會先下載，請稍候）…")
            try:
                self.model = WhisperModel(
                    self.cfg["whisper_model"],
                    device=self.cfg["whisper_device"],
                    compute_type=self.cfg["whisper_compute_type"],
                    download_root=str(MODELS_DIR),
                )
            except Exception as e:
                self.error = f"本機語音模型載入失敗（可能是公司網路擋住下載）：{e}"[:200]
                raise ProviderError(self.error, SESSION)
            self.notify("")
            return self.model

    def detect(self, model, audio: np.ndarray) -> str | None:
        """
        自動偵測語言。中英夾雜的句子常被判成英文，
        所以只要「中文」的可能性不低，就當成中文聽寫（英文單字會保留英文）。
        """
        forced = self.cfg.get("source_language")
        if forced:
            return forced
        try:
            lang, _prob, probs = model.detect_language(audio)
        except Exception:
            return None  # 交給 transcribe 自己偵測
        zh = sum(p for code, p in probs if is_chinese(code))
        if not is_chinese(lang) and zh >= 0.15:
            return "zh"
        return lang

    def transcribe(self, seg: Segment, prompt: str) -> tuple[str, str]:
        """回傳 (文字, 偵測到的語言)。"""
        model = self.ready_model()
        with self._wait_lock:
            self.waiting += 1
        with self.run_lock:  # CPU 一次只跑一句
            with self._wait_lock:
                self.waiting -= 1
                backlog = self.waiting > 0  # 後面還有句子在等
            return self._transcribe(model, seg, prompt, backlog)

    def _transcribe(self, model, seg: Segment, prompt: str, backlog: bool) -> tuple[str, str]:
        t0 = time.time()
        beam = self.beam
        if backlog and beam > 1:
            beam = 1  # 後面還有句子在排隊：這句先用快速設定，字幕才不會越拖越晚
        language = self.detect(model, seg.audio16k)
        if is_chinese(language or "") and not re.search(r"[\u4e00-\u9fff]", prompt or ""):
            prompt = ("以下是台灣的中文會議對話，可能中英夾雜。 " + (prompt or "")).strip()  # 避免英文提示詞把中文帶成英文
        segments, info = model.transcribe(
            seg.audio16k,
            language=language,
            initial_prompt=prompt or None,
            beam_size=beam,
            vad_filter=False,
            condition_on_previous_text=False,
            without_timestamps=True,
        )
        text = " ".join(s.text.strip() for s in segments).strip()
        self._measure(time.time() - t0, len(seg.audio16k) / 16000, beam)
        return text, (language or getattr(info, "language", "") or "")

    def _measure(self, spent: float, audio_sec: float, beam: int) -> None:
        """量這台電腦跑 Whisper 的速度；跟不上講話速度就自動改用快速設定。"""
        if audio_sec < 2:
            return
        rtf = spent / audio_sec  # 處理 1 秒錄音要幾秒
        self.rtf = rtf if self.rtf is None else 0.6 * self.rtf + 0.4 * rtf
        self.rtf_n += 1
        if self.rtf_n < 2:
            return
        if self.beam > 1 and beam > 1 and self.rtf > 0.75:
            self.beam = 1
            self.rtf, self.rtf_n = None, 0
            if self.notify:
                self.notify("這台電腦跑本機語音辨識比較慢，已自動改用快速設定，字幕才跟得上")
        elif beam == 1 and self.rtf > 0.9 and not self.slow_warned:
            self.slow_warned = True
            if self.notify:
                self.notify("這台電腦跑本機語音辨識太慢，字幕會延遲；可以把 config.json 的 whisper_model 改成 small")


def whisper_step(cfg: dict, whisper: "LocalWhisper", seg: Segment, history) -> tuple[str, str]:
    """用電腦上的 Whisper 聽寫，回傳 (文字, 語言)；沒聽到內容就回傳空字串。"""
    prompt_parts = []
    if cfg.get("glossary"):
        prompt_parts.append("Terms: " + ", ".join(cfg["glossary"]) + ".")
    if history:
        prompt_parts.append(" ".join(o or t for o, t in list(history)[-2:])[-400:])
    stt_prompt = " ".join(prompt_parts)
    try:
        orig, lang = whisper.transcribe(seg, stt_prompt)
    except ProviderError:
        raise
    except Exception as e:
        raise ProviderError(f"本機語音辨識失敗：{e}"[:160], 0, repr(e)) from e
    if not orig or is_hallucination(orig, stt_prompt):
        return "", lang
    return orig, lang


class LocalProvider:
    """Google 和 Claude 都暫時不能用時的最後備援：只用電腦上的 Whisper，不連網路、不花錢。
    中文照常顯示字幕；其他語言沒辦法翻譯，只顯示原文。"""
    group = "local"

    def __init__(self, cfg: dict, whisper: "LocalWhisper"):
        self.cfg = cfg
        self.whisper = whisper
        self.key = "local"
        self.label = "本機 Whisper"
        self.api_key = ""

    def configured(self) -> bool:
        return True

    def process(self, seg: Segment, history, on_update) -> tuple[str, str]:
        orig, lang = whisper_step(self.cfg, self.whisper, seg, history)
        if not orig:
            return "", ""
        if is_chinese(lang):
            return "", to_traditional(orig) if wants_traditional(self.cfg) else orig
        return "", f"[{(lang or '?').upper()} 未翻譯] {orig}"


class ClaudeProvider:
    group = "claude"

    def __init__(self, cfg: dict, whisper: "LocalWhisper | None", api_key: str, label: str = "Claude"):
        self.cfg = cfg
        self.whisper = whisper
        self.api_key = api_key
        self.key = f"claude:{label}"
        self.label = label
        self._client = None
        # 伺服器端備援只有部分模型支援（Haiku 不支援）
        self.no_fallbacks: set[str] = set()  # 這些模型不接受 fallbacks（自動發現後記住）
        self.no_effort: set[str] = set()

    # 執行中可以從右鍵選單換模型，所以每一句都依目前的 claude_model 決定
    @property
    def use_fallbacks(self) -> bool:
        m = self.cfg.get("claude_model", "")
        # 伺服器端備援只有部分模型支援（Haiku 不支援）
        return m.startswith(("claude-opus-5", "claude-fable-5", "claude-sonnet-5-5")) and m not in self.no_fallbacks

    @use_fallbacks.setter
    def use_fallbacks(self, on: bool) -> None:
        if not on:
            self.no_fallbacks.add(self.cfg.get("claude_model", ""))

    @property
    def use_effort(self) -> bool:
        return self.cfg.get("claude_model", "") not in self.no_effort

    @use_effort.setter
    def use_effort(self, on: bool) -> None:
        if not on:
            self.no_effort.add(self.cfg.get("claude_model", ""))

    def configured(self) -> bool:
        return bool(self.api_key)

    def client(self):
        if self._client is None:
            import anthropic

            self._client = anthropic.Anthropic(
                api_key=self.api_key, timeout=30.0, max_retries=1,
                base_url=self.cfg.get("anthropic_base_url") or None)  # 測試或公司代理伺服器用
        return self._client

    def process(self, seg: Segment, history, on_update) -> tuple[str, str]:
        orig, lang = whisper_step(self.cfg, self.whisper, seg, history)
        if not orig:
            return "", ""
        if is_chinese(lang):  # 中文：直接顯示字幕，不用翻譯
            return "", to_traditional(orig) if wants_traditional(self.cfg) else orig
        on_update(orig, "")

        user = ""
        h = history_text(history)
        if h:
            user += h + "\n\n"
        user += f"請把這段語音辨識文字翻譯成{self.cfg['target_language']}：\n{orig}"

        import anthropic

        for attempt in range(3):
            kwargs = dict(
                model=self.cfg["claude_model"],
                max_tokens=8000,
                system=translator_rules(self.cfg),
                messages=[{"role": "user", "content": user}],
            )
            if self.use_effort:
                kwargs["output_config"] = {"effort": self.cfg.get("claude_effort") or "low"}
            if self.use_fallbacks:
                # 被安全分類器擋下時，伺服器自動改用其他模型重試
                kwargs["betas"] = ["server-side-fallback-2026-07-01"]
                kwargs["fallbacks"] = "default"
            trans = ""
            try:
                with self.client().beta.messages.stream(**kwargs) as stream:
                    for piece in stream.text_stream:
                        trans += piece
                        on_update(orig, trans)
                    final = stream.get_final_message()
                break
            except anthropic.BadRequestError as e:
                msg = (e.message or "").lower()
                # 自動修正：這個帳戶或模型不支援某個選項時，拿掉它再試，並記住
                if not trans and "credit" not in msg and "billing" not in msg:
                    if self.use_fallbacks:
                        self.use_fallbacks = False
                        continue
                    if self.use_effort:
                        self.use_effort = False
                        continue
                raise self.classify(e) from e
            except Exception as e:
                raise self.classify(e) from e
        if final.stop_reason == "refusal":
            raise ProviderError("Claude 拒絕翻譯這一句", 0)
        trans = "".join(b.text for b in final.content if b.type == "text").strip() or trans.strip()
        if wants_traditional(self.cfg):
            trans = to_traditional(trans)
        return orig, trans

    @staticmethod
    def classify(e: Exception) -> ProviderError:
        import anthropic

        if isinstance(e, anthropic.AuthenticationError):
            return ProviderError("Claude API 金鑰錯誤", SESSION)
        if isinstance(e, anthropic.PermissionDeniedError):
            return ProviderError("Claude API 金鑰沒有權限", SESSION)
        if isinstance(e, anthropic.NotFoundError):
            return ProviderError("Claude 找不到模型，請檢查 claude_model", SESSION)
        if isinstance(e, anthropic.RateLimitError):
            wait = 60.0
            try:
                wait = float(e.response.headers.get("retry-after", wait))
            except Exception:
                pass
            return ProviderError("Claude 超過用量限制", max(10.0, wait))
        if isinstance(e, anthropic.BadRequestError):
            msg = e.message or ""
            if "credit" in msg.lower() or "billing" in msg.lower():
                return ProviderError("Claude 帳戶額度不足", SESSION)
            return ProviderError(f"Claude 錯誤：{msg}"[:160], 60, str(e))
        if isinstance(e, anthropic.APIStatusError):
            return ProviderError(f"Claude 服務暫時異常（{e.status_code}）", 15)
        if isinstance(e, anthropic.APIConnectionError):
            return ProviderError("連不上 Claude，可能是網路或公司防火牆", 30)
        return ProviderError(f"Claude 錯誤：{type(e).__name__}: {e}"[:160], 30)


# ---- 自動切換 ----------------------------------------------------------------
def _key_list(cfg: dict, list_name: str, single_name: str, env_names: tuple[str, ...]) -> list[str]:
    keys = cfg.get(list_name) or []
    if isinstance(keys, str):
        keys = [keys]
    if cfg.get(single_name):  # 舊版單一金鑰欄位
        keys = [cfg[single_name]] + list(keys)
    # 從網頁複製金鑰時常夾帶看不見的字元（零寬字元、不換行空白…）：全部去掉
    keys = [re.sub(r"[\s\u200b-\u200f\u2060\ufeff\u202a-\u202e]", "", k) for k in keys if isinstance(k, str)]
    # 範本裡的中文說明文字（例如「在這裡貼上…」）不算金鑰
    keys = [k for k in keys if k and k.isascii()]
    if not keys:
        keys = [os.environ[n] for n in env_names if os.environ.get(n)][:1]
    return list(dict.fromkeys(keys))  # 去掉重複


def build_providers(cfg: dict, whisper: "LocalWhisper | None") -> list[list]:
    """依 provider_order 建立各家服務；同一家的多把金鑰放在同一組，輪流使用。"""
    groups = []
    for name in cfg.get("provider_order") or ["google", "claude"]:
        if name == "google":
            keys = _key_list(cfg, "google_api_keys", "google_api_key", ("GEMINI_API_KEY", "GOOGLE_API_KEY"))
            labels = ["Google"] if len(keys) == 1 else [f"Google #{i + 1}" for i in range(len(keys))]
            groups.append([GoogleProvider(cfg, k, l) for k, l in zip(keys, labels)])
        elif name == "claude":
            keys = _key_list(cfg, "anthropic_api_keys", "anthropic_api_key", ("ANTHROPIC_API_KEY",))
            labels = ["Claude"] if len(keys) == 1 else [f"Claude #{i + 1}" for i in range(len(keys))]
            groups.append([ClaudeProvider(cfg, whisper, k, l) for k, l in zip(keys, labels)])
    groups = [g for g in groups if g]
    if groups and whisper is not None and cfg.get("local_fallback", True):
        groups.append([LocalProvider(cfg, whisper)])  # 全部額度用完時的最後備援
    return groups


class Router:
    """
    依順序使用各家服務：
    - 同一家有多把金鑰時輪流使用（分攤每分鐘額度）
    - 某一把出錯就暫停它一段時間，改用同一家的下一把
    - 同一家全部暫停時才換下一家；暫停時間到了自動恢復
    """

    def __init__(self, groups: list[list], notify):
        self.groups = groups
        self.providers = [p for g in groups for p in g]
        self.notify = notify
        for p in self.providers:
            if hasattr(p, "notify"):
                p.notify = notify
        self.blocked_until: dict[str, float] = {p.key: 0.0 for p in self.providers}
        self.reason: dict[str, str] = {}
        self.corr_blocked: dict[str, float] = {}  # 自動校正自己的暫停時間（不影響即時字幕）
        self.corr_noticed: set[str] = set()
        self.rr = [0] * len(groups)
        self.lock = threading.Lock()

    def set_first(self, name: str) -> None:
        """執行中切換使用順序：name（google 或 claude）排第一，本機 Whisper 永遠最後。"""
        with self.lock:
            rank = {name: 0, "local": 2}
            self.groups.sort(key=lambda g: rank.get(g[0].group, 1))
            self.rr = [0] * len(self.groups)

    def has(self, name: str) -> bool:
        return any(g[0].group == name for g in self.groups)

    def first_name(self) -> str:
        return self.groups[0][0].group if self.groups else ""

    def _usable(self, group: list) -> list:
        now = time.time()
        return [p for p in group if now >= self.blocked_until[p.key]]

    def plan(self) -> list:
        """這一句要依序嘗試的服務。"""
        order = []
        with self.lock:
            for gi, group in enumerate(self.groups):
                usable = self._usable(group)
                if usable:
                    start = self.rr[gi] % len(usable)
                    order += usable[start:] + usable[:start]
            # 輪到下一把（只在第一個還有可用金鑰的那一家輪替）
            for gi, group in enumerate(self.groups):
                if self._usable(group):
                    self.rr[gi] += 1
                    break
        return order

    def current_group(self) -> int | None:
        for gi, group in enumerate(self.groups):
            if self._usable(group):
                return gi
        return None

    def current(self):
        gi = self.current_group()
        return None if gi is None else self._usable(self.groups[gi])[0]

    def is_degraded(self) -> bool:
        return self.current_group() not in (0,)

    def status_text(self) -> str:
        gi = self.current_group()
        if gi is None:
            return "沒有可用的服務"
        group = self.groups[gi]
        usable = self._usable(group)
        name = {"google": "Google", "claude": "Claude"}.get(group[0].group, "本機 Whisper（外語不翻譯）")
        text = name if len(group) == 1 else f"{name}（{len(usable)}/{len(group)} 把金鑰可用）"
        if gi > 0:
            first = self.groups[0]
            soonest = min(first, key=lambda p: self.blocked_until[p.key])
            until = self.blocked_until[soonest.key]
            why = self.reason.get(soonest.key, "暫時無法使用")
            back = ""
            if until - time.time() < SESSION / 2:
                back = f"，{dt.datetime.fromtimestamp(until):%H:%M:%S} 自動切回"
            text += f"［{why}{back}］"
        return text

    def run(self, seg: Segment, history, on_update) -> tuple[str, str]:
        errors = []
        for p in self.plan():
            try:
                return p.process(seg, history, on_update)
            except ProviderError as e:
                msg = e.message.replace(p.group.capitalize() if p.group == "claude" else "Google",
                                        p.label, 1)  # 例如「Google #2 每分鐘額度用完」
                errors.append(msg)
                if e.block_sec > 0:
                    with self.lock:
                        self.blocked_until[p.key] = time.time() + e.block_sec
                        self.reason[p.key] = e.message
                    self.notify_error(f"{msg}，改用下一個")
                self.notify(("errlog", f"[{p.label}] {e.message}\n{e.detail}"))
                on_update("", "")  # 清掉失敗服務留下的半句
        # 全部都失敗：如果有 Google 只是「暫時」停用（例如剛剛忙線），不要等，直接再試一次
        now = time.time()
        with self.lock:
            retry = [p for p in self.providers
                     if p.group == "google" and now < self.blocked_until[p.key] < now + 120]
        for p in retry:
            try:
                out = p.process(seg, history, on_update)
                with self.lock:
                    self.blocked_until[p.key] = 0.0  # 又可以用了
                return out
            except ProviderError as e:
                errors.append(e.message)
        if not errors:
            raise ProviderError("沒有可用的服務（請檢查 config.json 的金鑰）")
        raise ProviderError("；".join(dict.fromkeys(errors)))

    def correction_ok(self) -> bool:
        """現在可以校正嗎：至少有一把 Google 金鑰可用，而且校正不會搶走即時字幕的額度。"""
        now = time.time()
        with self.lock:
            ready = [p for p in self.providers if p.group == "google" and now >= self.blocked_until[p.key]]
        return any(p.corr_headroom() for p in ready if self.corr_blocked.get(p.key, 0) <= now)

    def recovering_soon(self, within: float = 120) -> bool:
        """有服務只是暫時停用、很快就會恢復（例如忙線、每分鐘額度）。"""
        now = time.time()
        with self.lock:
            return any(now < t < now + within for t in self.blocked_until.values())

    def run_google(self, fn):
        """自動校正用：用 Google 的金鑰（輪流）執行 fn(provider)；全部不能用就回傳 None。

        校正用的是另一個模型（額度也分開算），所以校正出錯只暫停「校正」，
        不會影響即時字幕用的金鑰。"""
        now = time.time()
        for p in self.plan():
            if p.group != "google" or self.corr_blocked.get(p.key, 0) > now:
                continue
            try:
                return fn(p)
            except ProviderError as e:
                if e.block_sec > 0:
                    self.corr_blocked[p.key] = time.time() + e.block_sec
                self.notify(("errlog", f"[{p.label} 校正] {e.message}\n{e.detail}"))
                if e.block_sec >= SESSION and e.message not in self.corr_noticed:
                    self.corr_noticed.add(e.message)
                    self.notify(("notice", f"自動校正暫停（即時字幕不受影響）：{e.message}"))
        return None

    def notify_error(self, msg: str) -> None:
        self.notify(("error", msg))


class Pipeline:
    def __init__(self, cfg: dict, ui_q: queue.Queue, transcript: "TranscriptLog | None"):
        self.cfg = cfg
        self.ui_q = ui_q
        self.transcript = transcript
        self.whisper = LocalWhisper(cfg, lambda msg: ui_q.put(("notice", msg)))
        self.router = Router(build_providers(cfg, self.whisper), ui_q.put)

        self.pool = cf.ThreadPoolExecutor(max_workers=int(cfg.get("parallel_requests", 3)))
        self.history: collections.deque = collections.deque(maxlen=6)
        self.paused = threading.Event()
        self.busy = 0
        self._busy_lock = threading.Lock()
        self._next_id = 0
        self._last_skip_note = 0.0
        self._last_corr_note = 0.0
        self.stats = {"cut": 0, "shown": 0, "failed": 0, "empty": 0, "skipped": 0,
                      "corr_done": 0, "corr_skipped": 0, "corr_failed": 0}
        self.closing = False

        # 自動校正用：每一句的狀態（pending／done／dropped）、錄音和初稿
        self.records: dict[int, dict] = {}
        self.rec_lock = threading.Lock()
        self.cursor = 0           # 還沒寫進會議記錄的第一句
        self.final_context: collections.deque = collections.deque(maxlen=3)
        self.correcting = False
        self.inflight: list = []
        threading.Thread(target=self._corrector, daemon=True).start()

        if cfg.get("preload_whisper") and any(p.group in ("claude", "local") for p in self.router.providers):
            threading.Thread(target=self._preload, daemon=True).start()

    def _preload(self):
        try:
            self.whisper.load()
        except ProviderError as e:
            self.ui_q.put(("error", e.message))

    def configured_labels(self) -> list[str]:
        return [p.label for p in self.router.providers]

    # 由切句執行緒呼叫
    def submit(self, audio: np.ndarray, rate: int) -> None:
        self.stats["cut"] += 1
        self.stats["last_cut"] = time.time()
        if self.paused.is_set():
            return
        line_id = self._next_id
        self._next_id += 1
        self.ui_q.put(("reserve", line_id))  # 先佔位，字幕才會照講話順序排
        with self.rec_lock:
            self.records[line_id] = {"state": "pending"}
        with self._busy_lock:
            self.busy += 1
        self.pool.submit(self._work, Segment(audio, rate), line_id, dt.datetime.now(), time.time())

    def _set_record(self, line_id: int, **kw) -> None:
        with self.rec_lock:
            if line_id in self.records:
                self.records[line_id].update(kw)

    def _work(self, seg: Segment, line_id: int, ts: dt.datetime, queued_at: float = 0.0) -> None:
        def on_update(orig: str, trans: str) -> None:
            self.ui_q.put(("line", line_id, orig, trans, False))

        ok = False
        try:
            waited = time.time() - queued_at if queued_at else 0.0
            if waited > float(self.cfg.get("max_queue_delay_sec", 20)):
                # 處理速度跟不上（服務很慢或剛剛卡住）：略過太舊的句子，讓字幕追上現在
                self.ui_q.put(("fail", line_id, "處理跟不上，已略過"))
                self.stats["skipped"] += 1
                if time.time() - self._last_skip_note > 30:
                    self._last_skip_note = time.time()
                    self.ui_q.put(("notice", "處理速度跟不上，已略過幾句比較舊的，字幕會追上目前的內容"))
                return
            max_wait = float(self.cfg.get("max_queue_delay_sec", 20))
            while True:
                try:
                    orig, trans = self.router.run(seg, list(self.history), on_update)
                    break
                except ProviderError:
                    # 服務只是「暫時」不能用（忙線、每分鐘額度）：這句先等幾秒再試，不要直接丟掉
                    loading = self.whisper.loading and self.whisper.model is None and not self.whisper.error
                    if ((self.router.recovering_soon() or loading) and not self.closing
                            and time.time() - (queued_at or time.time()) + 3 < max_wait):
                        time.sleep(3)
                        continue
                    raise
            if not orig and not trans or is_hallucination(orig or trans):
                self.ui_q.put(("drop", line_id))  # 沒有人聲（只有音樂、雜音）
                self.stats["empty"] += 1
                return
            self.stats["shown"] += 1
            self.stats["last_shown"] = time.time()
            self.ui_q.put(("line", line_id, orig, trans, True))
            self.history.append((orig or trans, trans))
            self._set_record(line_id, state="done", seg=seg, orig=orig, trans=trans, ts=ts,
                             done_at=time.time())
            ok = True
        except ProviderError as e:
            self.ui_q.put(("fail", line_id, e.message.split("；")[0][:40]))
            self.stats["failed"] += 1
            self.ui_q.put(("error", e.message))
            self.ui_q.put(("errlog", f"{e.message}\n{e.detail}"))
        except Exception as e:
            import traceback

            self.ui_q.put(("drop", line_id))
            self.ui_q.put(("error", f"{type(e).__name__}: {e}"[:160]))
            self.ui_q.put(("errlog", traceback.format_exc()))
        finally:
            if not ok:  # 沒有內容或出錯：當作沒有這一句
                self._set_record(line_id, state="dropped")
            with self._busy_lock:
                self.busy -= 1


    # ---- 自動校正 ----------------------------------------------------------
    def _take_batch(self, force: bool = False) -> list[tuple[int, dict]]:
        """從還沒處理的句子裡，依順序取出已經完成的連續幾句。"""
        batch = []
        with self.rec_lock:
            i = self.cursor
            while i in self.records:
                r = self.records[i]
                if r["state"] == "pending":
                    break
                if r["state"] == "done":
                    batch.append((i, r))
                    if len(batch) >= 5:
                        break
                i += 1
            if not batch:
                # 前面只有被丟掉的句子：直接往後移
                while self.cursor in self.records and self.records[self.cursor]["state"] == "dropped":
                    del self.records[self.cursor]
                    self.cursor += 1
                return []
            # 再等等，湊幾句一起校正：前後文比較完整，請求次數也比較少（每分鐘額度有限）
            audio_sec = sum(len(r["seg"].audio16k) for _, r in batch) / 16000
            patience = 14 if self.cfg.get("segment_style", "quality") == "quality" else 5
            if (not force and len(batch) < 3 and audio_sec < 18
                    and time.time() - batch[0][1]["done_at"] < patience):
                return []
            last = batch[-1][0]
            for k in [k for k in self.records if self.cursor <= k <= last]:
                del self.records[k]
            self.cursor = last + 1
        return batch

    def _finalize(self, batch: list[tuple[int, dict]]) -> None:
        with self.rec_lock:  # 每一句只寫進會議記錄一次（結束時和校正執行緒可能同時寫）
            batch = [(lid, r) for lid, r in batch if not r.get("final")]
            for _lid, r in batch:
                r["final"] = True
        for _lid, r in batch:
            self.final_context.append(r["orig"] or r["trans"])
            if self.transcript:
                self.transcript.write(r["ts"], r["orig"], r["trans"])

    def _corrector(self) -> None:
        while True:
            time.sleep(0.3)
            try:
                batch = self._take_batch()
                if not batch:
                    continue
                self.inflight = batch
                try:
                    if self.cfg.get("auto_correct") and not self.paused.is_set():
                        if any(getattr(p, "subs_only_until", 0) > time.time() for p in self.router.providers):
                            pass  # Google 不肯逐字聽寫這段內容：校正也會被擋，不浪費額度
                        elif not self.router.correction_ok():
                            # 即時字幕只剩最後一個模型有額度：這幾句先不校正，額度恢復後自動繼續
                            self.stats["corr_skipped"] += len(batch)
                            if time.time() - self._last_corr_note > 300:
                                self._last_corr_note = time.time()
                                self.ui_q.put(("notice", "Google 額度吃緊，這幾句先不校正（額度恢復後自動繼續）"))
                        else:
                            self.correcting = True
                            self._correct(batch)
                finally:
                    self.correcting = False
                    self._finalize(batch)  # 校正失敗也要寫進會議記錄
                    self.inflight = []
            except Exception:
                import traceback

                self.ui_q.put(("errlog", "校正失敗：\n" + traceback.format_exc()))

    def _correct(self, batch: list[tuple[int, dict]]) -> None:
        segs = [r["seg"] for _, r in batch]
        drafts = [r["orig"] or r["trans"] for _, r in batch]
        context = "\n".join(self.final_context)
        items = self.router.run_google(lambda p: p.correct(segs, drafts, context))
        if not items:
            self.stats["corr_failed"] += len(batch)
            return  # 沒有 Google 可用或結果對不上：保留即時字幕
        self.stats["corr_done"] += len(batch)
        trad = wants_traditional(self.cfg)
        for (lid, r), it in zip(batch, items):
            text = (it.get("text") or "").strip()
            if not text or is_hallucination(text):
                continue  # 校正結果是空的：保留原本的
            if is_chinese(it.get("lang", "")):
                orig, trans = "", (to_traditional(text) if trad else text)
            else:
                tr = (it.get("translation") or "").strip() or r["trans"]
                orig, trans = text, (to_traditional(tr) if trad else tr)
            if (orig, trans) != (r["orig"], r["trans"]):
                r["orig"], r["trans"] = orig, trans
                self.ui_q.put(("line", lid, orig, trans, True))
                self.ui_q.put(("corrected", lid))

    def flush(self) -> None:
        """結束時，把還沒寫進會議記錄的句子寫進去（不再校正）。"""
        self.closing = True
        self._finalize(list(self.inflight))  # 正在校正的那幾句：用即時字幕的版本
        while True:
            batch = self._take_batch(force=True)
            if not batch:
                with self.rec_lock:
                    if not any(r["state"] == "done" for r in self.records.values()):
                        return
                    # 前面有還在處理中的句子：直接跳過它們
                    while self.cursor in self.records and self.records[self.cursor]["state"] != "done":
                        del self.records[self.cursor]
                        self.cursor += 1
                continue
            self._finalize(batch)


class TranscriptLog:
    def __init__(self):
        TRANSCRIPT_DIR.mkdir(exist_ok=True)
        self.path = TRANSCRIPT_DIR / dt.datetime.now().strftime("meeting_%Y%m%d_%H%M%S.txt")
        self.lock = threading.Lock()

    def write(self, ts: dt.datetime, orig: str, trans: str) -> None:
        with self.lock, open(self.path, "a", encoding="utf-8") as f:
            if orig:
                f.write(f"[{ts:%H:%M:%S}] {orig}\n")
                f.write(f"           {trans}\n\n")
            else:  # 中文：只有字幕
                f.write(f"[{ts:%H:%M:%S}] {trans}\n\n")


# --------------------------------------------------------------------------
# 浮動字幕視窗
# --------------------------------------------------------------------------
BG = "#101418"


def set_dpi_aware() -> None:
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def hide_from_capture(root) -> bool:
    """讓 Teams 分享螢幕、截圖時看不到這個視窗。"""
    if sys.platform != "win32":
        return False
    try:
        root.update_idletasks()
        user32 = ctypes.windll.user32
        WDA_EXCLUDEFROMCAPTURE = 0x11
        for hwnd in (user32.GetParent(root.winfo_id()), root.winfo_id()):
            if hwnd and user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE):
                return True
    except Exception:
        pass
    return False


class Overlay:
    def __init__(self, root, cfg: dict, ui_q: queue.Queue, pipeline: "Pipeline | None",
                 audio: "AudioController", on_quit):
        import tkinter as tk
        import tkinter.font as tkfont

        self.tk = tk
        self.root = root
        self.cfg = cfg
        self.ui_q = ui_q
        self.pipeline = pipeline
        self.audio = audio
        self.on_quit = on_quit
        self.lines: "collections.OrderedDict[int, dict]" = collections.OrderedDict()
        self.error_msg = ""
        self.error_until = 0.0
        self.notice = ""
        self.error_history: collections.deque = collections.deque(maxlen=10)

        root.title("即時翻譯字幕")
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.attributes("-alpha", float(cfg["opacity"]))
        root.configure(bg=BG)

        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        geo = cfg.get("window_geometry") or ""
        if not re.fullmatch(r"\d+x\d+\+-?\d+\+-?\d+", geo):
            w, h = min(1000, int(sw * 0.7)), 230
            geo = f"{w}x{h}+{(sw - w) // 2}+{sh - h - 90}"
        root.geometry(geo)

        family = cfg["font_family"]
        if family not in tkfont.families(root):
            for alt in ("Microsoft JhengHei", "微軟正黑體", "PingFang TC", "Noto Sans CJK TC",
                        "WenQuanYi Zen Hei"):
                if alt in tkfont.families(root):
                    family = alt
                    break
        self.family = family
        self.font_orig = tkfont.Font(root, family=family)
        self.font_trans = tkfont.Font(root, family=family, weight="bold")
        self.font_status = tkfont.Font(root, family=family, size=9)
        self._apply_font_size()

        top = tk.Frame(root, bg=BG)
        top.pack(fill="x", padx=10, pady=(4, 0))
        self.status = tk.Label(top, text="啟動中…", fg="#7f8c99", bg=BG, font=self.font_status, anchor="w")
        self.status.pack(side="left", fill="x", expand=True)
        self.close_btn = tk.Label(top, text="✕", fg="#7f8c99", bg=BG, font=self.font_status, cursor="hand2")
        self.close_btn.pack(side="right")
        self.close_btn.bind("<Button-1>", lambda e: self.quit())

        self.text = tk.Text(root, bg=BG, fg="#ffffff", wrap="word", bd=0, highlightthickness=0,
                            padx=10, pady=2, cursor="arrow", takefocus=0)
        self.text.pack(fill="both", expand=True)
        self.text.tag_configure("orig", font=self.font_orig, foreground="#9aa5b1", spacing1=6)
        self.text.tag_configure("trans", font=self.font_trans, foreground="#ffffff", spacing3=2)
        self.text.tag_configure("solo", spacing1=8)  # 中文字幕（沒有原文那一行）上方留一點空間
        self.text.tag_configure("pending", font=self.font_trans, foreground="#5d6b78", spacing3=2)
        self.text.configure(state="disabled")

        self.grip = tk.Label(root, text="◢", fg="#4a5663", bg=BG, cursor="size_nw_se" if sys.platform == "win32" else "bottom_right_corner")
        self.grip.place(relx=1.0, rely=1.0, anchor="se")

        for w in (root, top, self.status, self.text):
            w.bind("<ButtonPress-1>", self._drag_start)
            w.bind("<B1-Motion>", self._drag_move)
            w.bind("<Button-3>", self._menu_popup)
            w.bind("<Double-Button-1>", lambda e: self.toggle_original())
        self.text.bind("<ButtonRelease-1>", lambda e: "break")
        self.grip.bind("<ButtonPress-1>", self._resize_start)
        self.grip.bind("<B1-Motion>", self._resize_move)

        self.show_orig = tk.BooleanVar(value=bool(cfg["show_original"]))
        self.paused = tk.BooleanVar(value=False)
        m = tk.Menu(root, tearoff=0)
        self.device_menu = tk.Menu(m, tearoff=0, postcommand=self._fill_device_menu)
        self.device_var = tk.StringVar(value=audio.device_name)
        m.add_cascade(label="錄音裝置（喇叭／耳機）", menu=self.device_menu)
        # ---- 執行中切換服務和模型（下一句就生效）----
        router = pipeline.router if pipeline else None
        self.order_var = tk.StringVar(value=router.first_name() if router else "google")
        om = tk.Menu(m, tearoff=0)
        om.add_radiobutton(label="Google 優先（中文最準，建議）", value="google", variable=self.order_var,
                           command=self.set_order,
                           state="normal" if router and router.has("google") else "disabled")
        om.add_radiobutton(label="Claude 優先（中文由電腦上的 Whisper 聽寫）", value="claude",
                           variable=self.order_var, command=self.set_order,
                           state="normal" if router and router.has("claude") else "disabled")
        m.add_cascade(label="使用順序（Google／Claude）", menu=om)

        self.gmodel_var = tk.StringVar(value=self._google_choice())
        gm = tk.Menu(m, tearoff=0)
        for value, label in (("pro", "Pro（最準，較慢、較貴）"), ("flash", "Flash（準確度和速度平衡）"),
                             ("lite", "Flash-Lite（最快、最便宜）")):
            gm.add_radiobutton(label=label, value=value, variable=self.gmodel_var, command=self.set_google_model)
        m.add_cascade(label="Google 模型", menu=gm)

        self.cmodel_var = tk.StringVar(value=cfg.get("claude_model", ""))
        cm = tk.Menu(m, tearoff=0)
        for value, label in (("claude-opus-5-5", "Opus（翻譯最好）"), ("claude-sonnet-5-5", "Sonnet（平衡）"),
                             ("claude-haiku-5-5", "Haiku（最快、最便宜）")):
            cm.add_radiobutton(label=label, value=value, variable=self.cmodel_var, command=self.set_claude_model)
        m.add_cascade(label="Claude 模型（只用來翻譯外語）", menu=cm)
        self.correct_var = tk.BooleanVar(value=bool(cfg.get("auto_correct")))
        m.add_checkbutton(label="自動校正（幾秒後修正字幕，多用約 3～4 成額度）", variable=self.correct_var,
                          command=lambda: self.cfg.__setitem__("auto_correct", bool(self.correct_var.get())))
        self.long_var = tk.BooleanVar(value=cfg.get("segment_style", "quality") == "quality")
        m.add_checkbutton(label="長句模式（一次聽完整的一兩句，比較準，字幕晚幾秒）", variable=self.long_var,
                          command=self.set_segment_style)
        m.add_command(label="會議背景…（主題、講者口音，讓翻譯更準）", command=self.edit_context)
        m.add_separator()
        m.add_checkbutton(label="顯示原文（雙擊視窗切換）", variable=self.show_orig, command=self.render)
        m.add_command(label="字體放大", command=lambda: self.font_step(2))
        m.add_command(label="字體縮小", command=lambda: self.font_step(-2))
        m.add_command(label="更不透明", command=lambda: self.opacity_step(0.1))
        m.add_command(label="更透明", command=lambda: self.opacity_step(-0.1))
        m.add_separator()
        m.add_checkbutton(label="暫停翻譯", variable=self.paused, command=self.toggle_pause)
        m.add_command(label="清除字幕", command=self.clear)
        m.add_command(label="開啟會議記錄資料夾", command=self.open_transcripts)
        m.add_command(label="複製錯誤訊息（可以貼給 Claude 看）", command=self.copy_errors)
        m.add_separator()
        m.add_command(label="結束", command=self.quit)
        self.menu = m

        if cfg.get("hide_from_screen_share"):
            root.after(300, lambda: hide_from_capture(root))
        root.after(50, self._poll)

    # ---- 字幕內容 ----
    def _poll(self) -> None:
        changed = False
        try:
            while True:
                msg = self.ui_q.get_nowait()
                kind = msg[0]
                if kind == "reserve":
                    self.lines[msg[1]] = {"orig": "", "trans": "", "done": False}
                elif kind == "line":
                    _, lid, orig, trans, done = msg
                    if lid in self.lines:
                        self.lines[lid].update(orig=orig, trans=trans, done=done)
                        changed = True
                elif kind == "drop":
                    if self.lines.pop(msg[1], None) is not None:
                        changed = True
                elif kind == "fail":
                    # 這句沒翻到：留一行灰色說明，讓人知道不是程式當掉
                    if msg[1] in self.lines:
                        self.lines[msg[1]].update(orig="", trans="", done=True, fail=msg[2])
                        changed = True
                elif kind == "error":
                    self.error_msg = msg[1]
                    self.error_until = time.time() + 8
                elif kind == "notice":
                    self.notice = msg[1]
                elif kind == "errlog":
                    self._log_error(msg[1])
                elif kind == "corrected":
                    if msg[1] in self.lines:
                        self.lines[msg[1]]["corrected"] = True
                        changed = True
        except queue.Empty:
            pass
        # 只保留最後幾句有內容的字幕
        max_lines = int(self.cfg["max_lines"])
        visible = [k for k, v in self.lines.items() if v["orig"] or v["trans"]]
        for k in visible[: max(0, len(visible) - max_lines)]:
            del self.lines[k]
            changed = True
        if changed:
            self.render()
        self._update_status()
        self.root.after(50, self._poll)

    def render(self) -> None:
        t = self.text
        t.configure(state="normal")
        t.delete("1.0", "end")
        show = self.show_orig.get()
        lines = []
        for v in self.lines.values():
            if v.get("fail"):
                # 連續好幾句沒翻到時合成一行
                if lines and lines[-1].get("fail"):
                    lines[-1] = dict(lines[-1], n=lines[-1].get("n", 1) + 1, fail=v["fail"])
                else:
                    lines.append(dict(v, n=1))
            elif v["orig"] or v["trans"]:
                lines.append(v)
        for i, line in enumerate(lines):
            if line.get("fail"):
                n = line["n"]
                t.insert("end", f"（{'這句' if n == 1 else f'{n} 句'}沒翻到：{line['fail']}）", "pending")
                if i < len(lines) - 1:
                    t.insert("end", "\n", "trans")
                continue
            has_orig = show and line["orig"]
            if has_orig:
                t.insert("end", line["orig"] + "\n", "orig")
            if line["trans"]:
                t.insert("end", line["trans"], ("trans",) if has_orig else ("trans", "solo"))
            else:
                t.insert("end", "…" if not line["done"] else "（翻譯失敗）", "pending")
            if i < len(lines) - 1:
                t.insert("end", "\n", "trans")
        t.configure(state="disabled")
        t.see("end")

    def _update_status(self) -> None:
        now = time.time()
        if self.error_msg and now < self.error_until:
            self.status.configure(text="⚠ " + self.error_msg, fg="#ff8a80")
            return
        if self.paused.get():
            self.status.configure(text="⏸ 已暫停（右鍵選單繼續）", fg="#ffd166")
            return
        if self.notice:
            self.status.configure(text="⏳ " + self.notice, fg="#ffd166")
            return
        seg = self.audio.seg
        busy = self.pipeline.busy if self.pipeline else 0
        if seg is not None and seg.speaking:
            s = "● 有人在講話"
            color = "#7bd88f"
        else:
            s = "○ 聆聽中"
            color = "#7f8c99"
        if busy:
            s += f"　翻譯中 {busy}"
        if self.pipeline and self.pipeline.correcting:
            s += "　校正中"
        if self.pipeline:
            provider = self.pipeline.router.status_text()
            mode = "準確" if self.cfg.get("recognition_mode") == "accurate" else "快速"
            cur = self.pipeline.router.current()
            if cur is not None and cur.group == "claude":
                mode = claude_short(self.cfg.get("claude_model", ""))
            elif cur is not None and cur.group == "google":
                used = getattr(cur, "last_model", "") or self.cfg.get(
                    "google_model_accurate" if self.cfg.get("recognition_mode") == "accurate" else "google_model", "")
                # 例如「Pro」；Pro 額度用完暫時改用 Flash 時會顯示「Flash」
                mode = {"pro": "Pro", "flash": "Flash", "lite": "Flash-Lite"}[model_tier(used)]
            else:
                mode = ""
            s += f"　｜{provider}" + (f"・{mode}" if mode else "")
            if self.pipeline.router.is_degraded() and color != "#7bd88f":
                color = "#ffd166"
        s += f"　｜{self.audio.device_name}　｜右鍵：選單"
        self.status.configure(text=s, fg=color)

    # ---- 操作 ----
    def _fill_device_menu(self) -> None:
        dm = self.device_menu
        dm.delete(0, "end")
        self.device_var.set(self.audio.device_name)
        dm.add_command(label="使用 Windows 預設播放裝置", command=lambda: self.select_device(""))
        dm.add_separator()
        try:
            names = self.audio.device_names()
        except Exception as e:
            names = []
            dm.add_command(label=f"（讀取失敗：{e}）", state="disabled")
        for name in names:
            dm.add_radiobutton(label=name, value=name, variable=self.device_var,
                               command=lambda n=name: self.select_device(n))

    def set_segment_style(self) -> None:
        self.cfg["segment_style"] = "quality" if self.long_var.get() else "fast"
        seg = self.audio.seg
        if seg is not None:
            seg.apply_style()  # 下一句就生效
        self._flash("長句模式（比較準）" if self.long_var.get() else "短句模式（比較即時）")

    def edit_context(self) -> None:
        """輸入這場會議的背景；下一句就生效，也會存進 config.json。"""
        import tkinter as tk

        win = tk.Toplevel(self.root)
        win.title("會議背景")
        win.attributes("-topmost", True)
        tk.Label(win, justify="left", anchor="w", padx=12, pady=8, text=(
            "寫一兩句這場會議在講什麼，聽不清楚時程式會往這個主題去判斷。\n"
            "例如：SSD 市場規劃會議。講者是日本人，英文有日式口音。\n"
            "　　　會提到 NAND、TLC、QLC、PCIe、enterprise SSD、出貨量、ASP、各家廠商。\n"
            "可以寫：主題、講者是哪國人、常出現的產品名／公司名／縮寫。")).pack(fill="x")
        box = tk.Text(win, width=64, height=5, wrap="word", font=("Microsoft JhengHei UI", 11))
        box.pack(padx=12, fill="both", expand=True)
        box.insert("1.0", str(self.cfg.get("meeting_context") or ""))
        box.focus_set()

        def done(text=None):
            value = box.get("1.0", "end").strip() if text is None else text
            self.cfg["meeting_context"] = " ".join(value.split())
            try:
                save_config(self.cfg)
            except Exception:
                pass
            win.destroy()
            self._flash("會議背景已套用，下一句開始生效" if self.cfg["meeting_context"] else "已清除會議背景")

        row = tk.Frame(win)
        row.pack(pady=8)
        tk.Button(row, text="確定", width=10, command=done).pack(side="left", padx=4)
        tk.Button(row, text="清除", width=10, command=lambda: done("")).pack(side="left", padx=4)
        tk.Button(row, text="取消", width=10, command=win.destroy).pack(side="left", padx=4)
        self._context_win = win
        self._context_box = box
        self._context_done = done

    def _flash(self, msg: str) -> None:
        self.error_msg = msg
        self.error_until = time.time() + 3

    def _google_choice(self) -> str:
        if self.cfg.get("recognition_mode") != "accurate":
            return "lite"
        return model_tier(self.cfg.get("google_model_accurate") or "pro")

    def set_order(self) -> None:
        first = self.order_var.get()
        self.pipeline.router.set_first(first)  # 下一句就生效
        self.cfg["provider_order"] = [first, "claude" if first == "google" else "google"]
        self._flash("已切換為 " + ("Google 優先" if first == "google" else "Claude 優先"))

    def set_google_model(self) -> None:
        choice = self.gmodel_var.get()
        if choice == "lite":
            self.cfg["recognition_mode"] = "fast"
        else:
            self.cfg["recognition_mode"] = "accurate"
            self.cfg["google_model_accurate"] = choice  # pro／flash：自動挑最新的
            if self.pipeline:
                for p in self.pipeline.router.providers:
                    if p.group == "google":
                        p.models["accurate"] = choice
                        p.want_tier["accurate"] = model_tier(choice)
        if self.pipeline:
            for p in self.pipeline.router.providers:
                if p.group == "google":
                    p.last_model = ""
        self._flash("Google 已切換為 " + {"pro": "Pro", "flash": "Flash", "lite": "Flash-Lite"}[choice])

    def set_claude_model(self) -> None:
        self.cfg["claude_model"] = self.cmodel_var.get()  # 下一句就生效
        self._flash("Claude 已切換為 " + claude_short(self.cfg["claude_model"]))

    def select_device(self, name: str) -> None:
        try:
            self.audio.switch(name)
            self.cfg["device"] = name
            self.error_msg = ""
        except Exception as e:
            self.error_msg = f"無法切換裝置：{e}"
            self.error_until = time.time() + 8

    def toggle_original(self) -> None:
        self.show_orig.set(not self.show_orig.get())
        self.render()

    def toggle_pause(self) -> None:
        if self.pipeline:
            if self.paused.get():
                self.pipeline.paused.set()
            else:
                self.pipeline.paused.clear()

    def clear(self) -> None:
        self.lines.clear()
        self.render()

    def _apply_font_size(self) -> None:
        size = int(self.cfg["font_size"])
        self.font_trans.configure(size=size)
        self.font_orig.configure(size=max(9, int(size * 0.62)))

    def font_step(self, d: int) -> None:
        self.cfg["font_size"] = max(10, min(60, int(self.cfg["font_size"]) + d))
        self._apply_font_size()

    def opacity_step(self, d: float) -> None:
        self.cfg["opacity"] = round(max(0.3, min(1.0, float(self.cfg["opacity"]) + d)), 2)
        self.root.attributes("-alpha", self.cfg["opacity"])

    def _log_error(self, text: str) -> None:
        stamp = f"{dt.datetime.now():%Y-%m-%d %H:%M:%S}"
        self.error_history.append(f"{stamp}\n{text}")
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            with open(DATA_DIR / "errors.log", "a", encoding="utf-8") as f:
                f.write(f"{stamp}\n{text}\n\n")
        except Exception:
            pass

    def copy_errors(self) -> None:
        if self.pipeline:
            status = self.pipeline.router.status_text()
        else:
            status = ""
        info = (f"模式：{self.cfg.get('recognition_mode')}　模型：google={self.cfg.get('google_model')}"
                f"/{self.cfg.get('google_model_accurate')}, claude={self.cfg.get('claude_model')}, "
                f"語言={self.cfg.get('source_language') or '自動'}\n目前狀態：{status}\n\n")
        body = "\n\n".join(self.error_history) or "（目前沒有錯誤）"
        info += self._diagnostics() + "\n\n"
        self.root.clipboard_clear()
        self.root.clipboard_append(info + body)
        self.error_msg = "已複製錯誤訊息，可以直接貼上"
        self.error_until = time.time() + 3

    def _diagnostics(self) -> str:
        """「翻幾句就沒反應」時用來判斷卡在哪一步（不含金鑰）。"""
        now = time.time()

        def ago(t):
            return f"{now - t:.0f} 秒前" if t else "從來沒有"

        lines = ["診斷："]
        a = self.audio
        lines.append(f"- 最後收到聲音：{ago(getattr(a, 'last_audio', 0))}")
        if a.seg is not None:
            lines.append(f"- 目前音量 {a.seg.last_db:.0f} dB／判斷有人講話的門檻 {a.seg.threshold():.0f} dB"
                         f"（背景 {a.seg.noise_db:.0f} dB）")
        if self.pipeline:
            st = self.pipeline.stats
            lines.append(f"- 自動校正：{'開' if self.cfg.get('auto_correct') else '關'}，已校正 {st['corr_done']} 句、"
                         f"因額度吃緊略過 {st['corr_skipped']} 句、失敗 {st['corr_failed']} 句；"
                         f"{'長句' if self.cfg.get('segment_style', 'quality') == 'quality' else '短句'}模式；"
                         f"會議背景：{'已設定' if self.cfg.get('meeting_context') else '未設定'}")
            lines.append(f"- 切出 {st['cut']} 句（最後一句 {ago(st.get('last_cut', 0))}）、顯示 {st['shown']} 句"
                         f"（最後 {ago(st.get('last_shown', 0))}）、沒翻到 {st['failed']}、略過 {st['skipped']}、"
                         f"沒有人聲 {st['empty']}、處理中 {self.pipeline.busy}")
            for p in self.pipeline.router.providers:
                if p.group == "google":
                    gs = getattr(p, "stats", {})
                    lines.append(f"- {p.label}：模型 {getattr(p, 'last_model', '') or '-'}，"
                                 f"額度用完 {gs.get('quota', 0)} 次（最近：{gs.get('last_quota', '-')}），"
                                 f"被 Google 擋掉 {gs.get('blocked', 0)} 次（{gs.get('last_blocked', '-')}），"
                                 f"只顯示翻譯模式：{'是' if getattr(p, 'subs_only_until', 0) > now else '否'}")
        return "\n".join(lines)

    def open_transcripts(self) -> None:
        TRANSCRIPT_DIR.mkdir(exist_ok=True)
        if sys.platform == "win32":
            os.startfile(TRANSCRIPT_DIR)  # type: ignore[attr-defined]

    def quit(self) -> None:
        self.cfg["window_geometry"] = self.root.geometry()
        self.cfg["show_original"] = bool(self.show_orig.get())
        self.on_quit()
        self.root.destroy()

    # ---- 拖曳、縮放、選單 ----
    def _drag_start(self, e):
        self._dx = e.x_root - self.root.winfo_x()
        self._dy = e.y_root - self.root.winfo_y()
        return "break"

    def _drag_move(self, e):
        self.root.geometry(f"+{e.x_root - self._dx}+{e.y_root - self._dy}")
        return "break"

    def _resize_start(self, e):
        self._rs = (e.x_root, e.y_root, self.root.winfo_width(), self.root.winfo_height())
        return "break"

    def _resize_move(self, e):
        x0, y0, w0, h0 = self._rs
        w = max(300, w0 + e.x_root - x0)
        h = max(90, h0 + e.y_root - y0)
        self.root.geometry(f"{w}x{h}")
        return "break"

    def _menu_popup(self, e):
        try:
            self.menu.tk_popup(e.x_root, e.y_root)
        finally:
            self.menu.grab_release()
        return "break"


# --------------------------------------------------------------------------
# 主程式
# --------------------------------------------------------------------------
class AudioController:
    """管理錄音裝置和切句；可以在執行中切換裝置（例如改成耳機）。"""

    def __init__(self, cfg: dict, on_segment):
        self.cfg = cfg
        self.on_segment = on_segment
        self.q: queue.Queue = queue.Queue()
        self.capture: LoopbackCapture | None = None
        self.seg: Segmenter | None = None
        self.device_name = ""
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.last_audio = 0.0

    def switch(self, hint: str) -> int:
        new = LoopbackCapture(hint, self.q)
        rate = new.start()  # 失敗會丟出例外，舊裝置繼續用
        with self.lock:
            old = self.capture
            self.capture = new
            self.seg = Segmenter(rate, self.cfg, self.on_segment)
            self.device_name = new.device_name
        if old:
            old.stop()
        return rate

    def device_names(self) -> list[str]:
        import pyaudiowpatch as pyaudio

        pa = pyaudio.PyAudio()
        try:
            return [d["name"].replace(" [Loopback]", "") for d in list_loopback_devices(pa)]
        finally:
            pa.terminate()

    def run(self) -> None:
        end_sil = float(self.cfg["end_silence_sec"])
        last = time.time()
        while not self.stop_event.is_set():
            try:
                src, a = self.q.get(timeout=0.1)
            except queue.Empty:
                # 沒有任何聲音在播放時 Windows 不會送資料，要自己判斷句子結束
                if self.seg and time.time() - last > end_sil:
                    self.seg.flush()
                continue
            last = time.time()
            self.last_audio = last
            with self.lock:
                seg = self.seg
                capture = self.capture
            # 切換裝置時，舊裝置殘留的聲音（取樣率可能不同）直接丟掉
            if seg and src is capture and len(a):
                seg.feed(a)

    def stop(self) -> None:
        self.stop_event.set()
        if self.capture:
            self.capture.stop()


def fatal(msg: str) -> int:
    """印出錯誤；打包成 .exe（沒有命令列視窗）時改用對話框顯示。"""
    print(msg)
    if sys.stdout is None or getattr(sys, "frozen", False):
        try:
            import tkinter as tk
            from tkinter import messagebox

            r = tk.Tk()
            r.withdraw()
            messagebox.showerror("即時翻譯字幕", msg)
            r.destroy()
        except Exception:
            pass
    return 1


def check_install(cfg: dict) -> list[str]:
    problems = []
    for mod, pkg in (("pyaudiowpatch", "PyAudioWPatch"), ("google.genai", "google-genai"),
                     ("anthropic", "anthropic"), ("faster_whisper", "faster-whisper"),
                     ("opencc", "opencc-python-reimplemented"),
                     ("tkinter", "tkinter（安裝 Python 時要勾選 tcl/tk）")):
        try:
            __import__(mod)
        except Exception as e:
            problems.append(f"缺少套件 {pkg}：{e}")
    return problems


def missing_keys_message(cfg: dict) -> str | None:
    if build_providers(cfg, None):
        return None
    return (f"請先在設定檔填入 API 金鑰（至少一把）：\n{CONFIG_PATH}\n\n"
            '"google_api_keys": ["AIza...", "AIza..."],\n'
            '"anthropic_api_keys": ["sk-ant-..."],')


def main() -> int:
    ap = argparse.ArgumentParser(description="Teams / 電腦聲音即時翻譯字幕")
    ap.add_argument("--list-devices", action="store_true", help="列出可以錄的輸出裝置")
    ap.add_argument("--check", action="store_true", help="只檢查安裝和設定，不啟動")
    args = ap.parse_args()

    if sys.platform == "win32" and sys.stdout is not None:
        try:
            sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
        except Exception:
            pass

    if args.list_devices:
        print_devices()
        return 0

    try:
        cfg = load_config()
    except ConfigError as e:
        return fatal(str(e))

    if args.check:
        problems = check_install(cfg)
        if problems:
            print("\n".join(problems))
            return 1
        msg = missing_keys_message(cfg)
        if msg:
            print(msg)
            return 3  # start.bat 會用記事本打開 config.json
        groups = build_providers(cfg, None)
        g = sum(len(x) for x in groups if x[0].group == "google")
        c = sum(len(x) for x in groups if x[0].group == "claude")
        print(f"檢查通過。Google 金鑰 {g} 把，Claude 金鑰 {c} 把")
        if not c:
            print("（提醒：沒有 Claude 金鑰，Google 額度用完時就沒有備援）")
        return 0

    msg = missing_keys_message(cfg)
    if msg:
        return fatal(msg)

    use_windows_cert_store()
    set_dpi_aware()

    import tkinter as tk

    ui_q: queue.Queue = queue.Queue()
    transcript = TranscriptLog() if cfg.get("save_transcript") else None
    pipeline = Pipeline(cfg, ui_q, transcript)
    for msg in CONFIG_NOTICES:
        ui_q.put(("notice", msg))

    audio = AudioController(cfg, pipeline.submit)
    try:
        rate = audio.switch(cfg.get("device", ""))
    except Exception as e:
        return fatal(f"無法開始錄音：{e}")
    print(f"正在聆聽：{audio.device_name}（{rate} Hz）")
    print("使用順序：" + " → ".join(pipeline.configured_labels()))
    if transcript:
        print(f"會議記錄：{transcript.path}")
    threading.Thread(target=audio.run, daemon=True).start()

    def on_quit():
        audio.stop_event.set()
        save_config(cfg)
        pipeline.flush()

    root = tk.Tk()
    Overlay(root, cfg, ui_q, pipeline, audio, on_quit)
    try:
        root.mainloop()
    except KeyboardInterrupt:
        on_quit()
    finally:
        audio.stop()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except BaseException:
        import traceback

        err = traceback.format_exc()
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            (DATA_DIR / "error.log").write_text(err, encoding="utf-8")
        except Exception:
            pass
        sys.exit(fatal("程式發生錯誤：\n\n" + err[-1500:]))
