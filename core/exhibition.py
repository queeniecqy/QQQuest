"""
展覽房間（Unity ExhibitionTemplate 專用）

設定檔都放在 data/exhibition/<room_id>/：
    layouts/<名稱>.json   保存的設定（可以有很多份）
    active.json           目前生效的設定；Socket Server 啟動時載入，設備連線後自動套用
    textures/             作品貼圖（檔名為內容雜湊，同一張圖只存一次）
    catalog.json          Unity 回報的作品清單（由 exhibition_socket_server.js 寫入）
"""
import copy
import hashlib
import io
import json
import re
import socket
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from config.settings import DATA_DIR
from core.room import Room
from core.socket_client import SocketClient
from utils.logger import get_logger

logger = get_logger(__name__)

ROOM_TYPE = "exhibition"
DEFAULT_PORT = 3100
DEFAULT_PACKAGE = "com.JY.creativeCoding"
ACTIVITY = "com.unity3d.player.UnityPlayerGameActivity"
TEXTURE_SUBDIR = "exhibition_textures"   # 與 Unity ExhibitionRoomClient.TextureFolder 一致
MAX_TEXTURE_SIZE = 2048                  # Quest 記憶體考量
TEXTURE_SLOTS = {"board": "展板", "label": "說明牌"}

# 還沒有任何設備連線過時使用的作品清單（取自 ExhibitionTemplate.unity）
_BUILTIN_CATALOG = Path(__file__).resolve().parent.parent / "config" / "exhibition_catalog.json"
_TEXTURE_NAME = re.compile(r"^tex_[0-9a-f]{16}\.(jpg|png)$")


# --------------------------------------------------------------------------
# 設定（layout）
# --------------------------------------------------------------------------

def is_exhibition_room(room: Room) -> bool:
    return getattr(room, "room_type", None) == ROOM_TYPE


def new_layout() -> Dict[str, Any]:
    return {"version": 1, "exhibition": {"all": new_pose(), "devices": {}}, "targets": {}, "textures": {}}


def new_pose(with_scale: bool = False) -> Dict[str, Any]:
    pose: Dict[str, Any] = {"position": {"x": 0.0, "y": 0.0, "z": 0.0}, "rotation": {"x": 0.0, "y": 0.0, "z": 0.0}}
    if with_scale:
        pose["scale"] = 1.0
    return pose


def _number(value: Any, default: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    value = float(value)
    return value if value == value and abs(value) != float("inf") else default


def _clean_pose(raw: Any, with_scale: bool = False) -> Dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    pose = new_pose(with_scale)
    for field in ("position", "rotation"):
        src = raw.get(field) if isinstance(raw.get(field), dict) else {}
        for axis in "xyz":
            pose[field][axis] = _number(src.get(axis), 0.0)
    if with_scale:
        scale = _number(raw.get("scale"), 1.0)
        pose["scale"] = scale if scale > 0 else 1.0
    return pose


def clean_layout(raw: Any) -> Dict[str, Any]:
    """整理成標準格式：補齊欄位、丟掉不合法與「等於沒調整」的項目。讀檔、匯入都經過這裡。"""
    if not isinstance(raw, dict):
        raise ValueError("設定檔格式不正確（最外層必須是物件）")
    if raw and not any(k in raw for k in ("exhibition", "targets", "textures")):
        raise ValueError("這不是展覽房間的設定檔")

    out = new_layout()
    ex = raw.get("exhibition") if isinstance(raw.get("exhibition"), dict) else {}
    out["exhibition"]["all"] = _clean_pose(ex.get("all"))
    for device_id, pose in (ex.get("devices") or {}).items():
        cleaned = _clean_pose(pose)
        if cleaned != new_pose():
            out["exhibition"]["devices"][str(device_id)] = cleaned

    for path, pose in (raw.get("targets") or {}).items():
        cleaned = _clean_pose(pose, with_scale=True)
        if cleaned != new_pose(True):
            out["targets"][str(path)] = cleaned

    for work, slots in (raw.get("textures") or {}).items():
        for slot, tex in (slots or {}).items():
            if slot in TEXTURE_SLOTS and isinstance(tex, dict) and _TEXTURE_NAME.match(str(tex.get("file", ""))):
                out["textures"].setdefault(str(work), {})[slot] = {
                    "file": tex["file"],
                    "fit": tex.get("fit") is not False,
                    "source": str(tex.get("source", "")),
                }
    return out


def layout_textures(layout: Dict[str, Any]) -> List[str]:
    """這份設定用到的貼圖檔名（不重複）。"""
    return sorted({t["file"] for slots in layout["textures"].values() for t in slots.values()})


class ExhibitionStore:
    """單一展覽房間的檔案存取。"""

    def __init__(self, room_id: str):
        self.dir = DATA_DIR / "exhibition" / room_id
        self.layouts_dir = self.dir / "layouts"
        self.textures_dir = self.dir / "textures"
        self.active_file = self.dir / "active.json"
        for d in (self.layouts_dir, self.textures_dir):
            d.mkdir(parents=True, exist_ok=True)

    # ── 設定檔 ──

    @staticmethod
    def safe_name(name: str) -> str:
        return re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name or "").strip(" .")[:60]

    def list_layouts(self) -> List[str]:
        return sorted(p.stem for p in self.layouts_dir.glob("*.json"))

    def load(self, name: str) -> Dict[str, Any]:
        path = self.layouts_dir / f"{self.safe_name(name)}.json"
        return clean_layout(json.loads(path.read_text(encoding="utf-8")))

    def save(self, name: str, layout: Dict[str, Any]) -> str:
        """保存成一份具名設定，並設為目前生效的設定。回傳實際使用的名稱。"""
        name = self.safe_name(name)
        if not name:
            raise ValueError("請輸入設定名稱")
        layout = clean_layout(layout)
        self._write(self.layouts_dir / f"{name}.json", layout)
        self._write(self.active_file, {"name": name, **layout})
        return name

    def delete(self, name: str):
        (self.layouts_dir / f"{self.safe_name(name)}.json").unlink(missing_ok=True)

    def load_active(self) -> Tuple[Optional[str], Dict[str, Any]]:
        """目前生效的設定 (名稱, 設定)；還沒保存過則為 (None, 空白設定)。"""
        try:
            raw = json.loads(self.active_file.read_text(encoding="utf-8"))
            return raw.get("name"), clean_layout(raw)
        except FileNotFoundError:
            return None, new_layout()
        except (ValueError, AttributeError) as e:
            logger.error(f"展覽設定檔損壞，改用空白設定: {self.active_file} - {e}")
            return None, new_layout()

    @staticmethod
    def _write(path: Path, data: Dict[str, Any]):
        # 先寫暫存檔再改名，避免寫到一半中斷而留下壞檔
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)

    # ── 作品清單 ──

    def catalog(self) -> List[Dict[str, Any]]:
        for path in (self.dir / "catalog.json", _BUILTIN_CATALOG):
            try:
                works = json.loads(path.read_text(encoding="utf-8"))
                if works:
                    return works
            except (FileNotFoundError, ValueError):
                continue
        return []

    # ── 貼圖 ──

    def add_texture(self, data: bytes) -> str:
        """把上傳的圖片轉成適合 Quest 的大小與格式，回傳檔名。"""
        from PIL import Image, ImageOps

        image = ImageOps.exif_transpose(Image.open(io.BytesIO(data)))
        image.thumbnail((MAX_TEXTURE_SIZE, MAX_TEXTURE_SIZE), Image.Resampling.LANCZOS)
        has_alpha = image.mode in ("RGBA", "LA") or "transparency" in image.info
        buf = io.BytesIO()
        if has_alpha:
            image.convert("RGBA").save(buf, "PNG")
        else:
            image.convert("RGB").save(buf, "JPEG", quality=90)
        content = buf.getvalue()
        name = f"tex_{hashlib.sha1(content).hexdigest()[:16]}.{'png' if has_alpha else 'jpg'}"
        (self.textures_dir / name).write_bytes(content)
        return name

    def texture_path(self, file: str) -> Path:
        return self.textures_dir / file


# --------------------------------------------------------------------------
# Socket Server
# --------------------------------------------------------------------------

def lan_ip() -> str:
    """這台電腦的區網 IP（不會真的送出封包）。"""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def server_ip_for_device(room: Room) -> str:
    """頭顯要連的位址；0.0.0.0 只是監聽用，不能拿來連線。"""
    return lan_ip() if room.socket_ip in (None, "", "0.0.0.0") else room.socket_ip


def _command(room: Room, command: str, data: Optional[dict] = None) -> Tuple[bool, dict]:
    host = "127.0.0.1" if room.socket_ip in (None, "", "0.0.0.0") else room.socket_ip
    client = SocketClient(host, room.socket_port)
    try:
        ok, msg = client.connect(timeout=2)
        if not ok:
            return False, {"message": msg}
        ok, resp = client.send_command(command, data)
        return ok and bool(resp.get("success")), resp
    finally:
        client.disconnect()


def send_layout(room: Room, layout: Dict[str, Any]) -> Tuple[bool, dict]:
    """更新 server 目前的設定，並立即送給所有連線中的設備。"""
    return _command(room, "exhibition_set_layout", {"layout": copy.deepcopy(layout)})


def get_status(room: Room) -> Tuple[bool, dict]:
    return _command(room, "exhibition_status")


# --------------------------------------------------------------------------
# ADB
# --------------------------------------------------------------------------

def _adb(serial: str, *args: str, timeout: int = 60) -> Tuple[bool, str]:
    try:
        r = subprocess.run(["adb", "-s", serial, *args], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout)
        out = (r.stdout + r.stderr).strip()
        return r.returncode == 0, out
    except subprocess.TimeoutExpired:
        return False, "ADB 逾時"
    except OSError as e:
        return False, str(e)


def remote_texture_dir(package: str) -> str:
    return f"/sdcard/Android/data/{package}/files/{TEXTURE_SUBDIR}"


def push_textures(serial: str, package: str, files: List[Path]) -> Tuple[bool, str]:
    """把貼圖推到單台頭顯。已存在且大小相同的會略過。"""
    if not files:
        return True, "沒有需要傳送的貼圖"
    remote = remote_texture_dir(package)

    ok, out = _adb(serial, "shell", "ls", "-l", remote, timeout=15)
    if not ok:
        # 資料夾要由 App 自己建立，否則 App 可能沒有讀取權限
        if "No such file" in out:
            return False, "頭顯上還沒有貼圖資料夾，請先啟動一次新版 App"
        return False, out or "無法連線到頭顯"
    existing = {}
    for line in out.splitlines():
        cols = line.split()   # -rw-rw---- 1 user group 大小 日期 時間 檔名
        if len(cols) >= 8 and cols[4].isdigit():
            existing[cols[-1]] = int(cols[4])

    todo = [f for f in files if existing.get(f.name) != f.stat().st_size]
    for f in todo:
        ok, out = _adb(serial, "push", str(f), f"{remote}/{f.name}", timeout=120)
        if not ok:
            return False, f"{f.name}: {out.splitlines()[-1] if out else '傳送失敗'}"
    return True, f"傳送 {len(todo)} 張" + (f"，略過已存在的 {len(files) - len(todo)} 張" if len(files) > len(todo) else "")


def launch_app(serial: str, package: str, server_ip: str, server_port: int) -> Tuple[bool, str]:
    """重新啟動 App 並帶入 Socket Server 位址。"""
    _adb(serial, "shell", "am", "force-stop", package, timeout=15)
    ok, out = _adb(serial, "shell", "am", "start", "-n", f"{package}/{ACTIVITY}",
                   "--es", "qqquest_server_ip", server_ip, "--ei", "qqquest_server_port", str(server_port), timeout=30)
    if not ok or "Error" in out:
        return False, out or "啟動失敗"
    return True, "已啟動"


def for_each_device(devices: list, func) -> List[Tuple[str, bool, str]]:
    """同時對多台設備執行 func(adb_serial)，回傳 [(顯示名稱, 成功, 訊息)]。"""
    if not devices:
        return []
    with ThreadPoolExecutor(max_workers=min(8, len(devices))) as pool:
        results = list(pool.map(lambda d: func(d.connection_string), devices))
    return [(d.display_name, ok, msg) for d, (ok, msg) in zip(devices, results)]
