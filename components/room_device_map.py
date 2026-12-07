"""
房間設備地圖（俯視圖）

取代房間視圖最下方的設備清單：
  • 地圖上顯示每台 Quest 的即時位置（來自 Unity 心跳的 head_position / head_forward）
  • 滑過設備 → 浮出詳細資訊小卡片
  • 點一下設備 → 右側操作面板（執行動作 / 監看設備 / 移出房間，與原本卡片右上角「⋮」相同）
  • 沒有位置的設備（離線、App 沒開、伺服器沒啟動…）列在地圖下方，一樣可以滑過、點選

參考 vrcontrol 的 room-minimap（座標投影、6×6 m 預設場地、過舊判定），改寫成 Streamlit 雙向元件。
"""
import re
import socket as _socket
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import streamlit as st
import streamlit.components.v1 as components

from config.constants import DeviceStatus
from utils.logger import get_logger

logger = get_logger(__name__)

_FRONTEND = Path(__file__).parent / "room_map_frontend"
_map_component = components.declare_component("room_device_map", path=str(_FRONTEND))

STALE_SECONDS = 5          # 位置超過幾秒沒更新算「過舊」（同 vrcontrol）
HEARTBEAT_ALIVE_SECONDS = 10
STATUS_CACHE_TTL = 30      # 電量／溫度用 adb 查，30 秒更新一次，避免每 2 秒敲所有設備

STATE_TEXT = {
    "live": "即時定位中", "stale": "位置過舊", "no_pos": "未回報位置",
    "no_app": "App 未連線", "no_socket": "伺服器未啟動", "offline": "離線",
}
STATE_ICON = {"live": "🟢", "stale": "⚪", "no_pos": "🟡", "no_app": "🟡", "no_socket": "🟣", "offline": "🔴"}
ADB_TEXT = {
    DeviceStatus.ONLINE: "在線", DeviceStatus.OFFLINE: "離線（offline）",
    DeviceStatus.NOT_CONNECTED: "未連接", DeviceStatus.ADB_NOT_ENABLED: "WiFi ADB 未開",
}
_TIME_RE = re.compile(r"\b(\d{1,2}:\d{2}(?::\d{2})?)\b")


# ----------------------------------------------------------------------
# 資料
# ----------------------------------------------------------------------

def fetch_players(room) -> Tuple[str, List[dict]]:
    """
    向房間 Socket Server 查 who。
    Returns: (狀態, 玩家列表)；狀態為 "none"（沒設定）/ "stopped"（連不上）/ "running"
    逾時設短（1 秒）：地圖每 2 秒刷新，連不上時不能卡住整個畫面。
    """
    if not (room.socket_ip and room.socket_port):
        return "none", []
    from core.socket_client import SocketClient
    client = SocketClient(room.socket_ip, room.socket_port)
    try:
        ok, _ = client.connect(timeout=1)
        if not ok:
            return "stopped", []
        ok, resp = client.send_command("who")
        if ok and isinstance(resp, dict):
            return "running", list(resp.get("players") or [])
        return "running", []
    except (OSError, _socket.timeout):
        return "stopped", []
    except Exception as e:  # noqa: BLE001
        logger.debug(f"room map who 失敗: {e}")
        return "stopped", []
    finally:
        try:
            client.disconnect()
        except Exception:
            pass


def match_players(players: List[dict], devices, alias_resolver: Optional[Callable] = None) -> Dict[str, dict]:
    """把 socket 玩家對應到房間內的登記設備：先比 IP，再比 device_id，最後比別名。"""
    by_ip = {d.ip: d for d in devices if d.ip}
    by_id = {d.device_id: d for d in devices}
    by_alias = {(d.alias or d.display_name): d for d in devices}
    out: Dict[str, dict] = {}
    for p in players:
        d = by_ip.get(p.get("address") or "") or by_id.get(p.get("device_id") or "")
        if not d and alias_resolver:
            try:
                d = by_alias.get(alias_resolver(p.get("device_id")) or "")
            except Exception:
                d = None
        if d and d.device_id not in out:
            out[d.device_id] = p
    return out


def _cached_device_status(room_id: str, devices) -> Dict[str, dict]:
    """電量／溫度等 adb 狀態，房間內在線設備每 30 秒查一次。"""
    key = f"room_map_status_{room_id}"
    cache = st.session_state.get(key) or {"ts": 0, "data": {}}
    online = [d.connection_string for d in devices if d.status == DeviceStatus.ONLINE]
    if online and time.time() - cache["ts"] > STATUS_CACHE_TTL:
        try:
            data = st.session_state.adb_manager.get_status_batch(online)
            cache = {"ts": time.time(), "data": data or {}}
            st.session_state[key] = cache
        except Exception as e:  # noqa: BLE001
            logger.debug(f"room map 狀態查詢失敗: {e}")
    return cache["data"]


def _vec(v) -> Optional[dict]:
    if isinstance(v, dict) and v.get("x") is not None and v.get("z") is not None:
        try:
            return {"x": float(v["x"]), "z": float(v["z"])}
        except (TypeError, ValueError):
            return None
    return None


def _num(v) -> Optional[float]:
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


def _headset_height(p: Optional[dict]) -> dict:
    """頭盔離地高度（HeadsetHeightData）：MRUK 地面量的、系統地面（追蹤原點）量的，以及兩個地面的落差。"""
    h = (p or {}).get("headset_height") or {}
    tracked = bool(h.get("tracking_valid"))
    return {
        "reported": bool(h),
        "tracking_valid": tracked,
        "mruk_m": _num(h.get("head_height_mruk_m")) if tracked and h.get("head_height_mruk_valid") else None,
        "system_m": _num(h.get("head_height_tracking_m")) if tracked and h.get("head_height_tracking_valid") else None,
        "floor_offset_m": _num(h.get("floor_offset_tracking_m")) if tracked and h.get("head_height_mruk_valid") else None,
    }


def _mruk_visualization(p: Optional[dict]) -> Optional[dict]:
    m = (p or {}).get("mruk_visualization")
    if not m:
        return None
    return {
        "requested": bool(m.get("requested_visible")),
        "visible": bool(m.get("visible")),
        "ready": bool(m.get("ready")),
        "mesh_count": m.get("mesh_count"),
        "status": m.get("status") or "",
        "error": m.get("error") or "",
    }


def build_device_rows(room, devices, socket_state, players, alias_resolver=None) -> List[dict]:
    now = time.time()
    matched = match_players(players, devices, alias_resolver)
    status = _cached_device_status(room.room_id, devices)
    rows = []
    for d in devices:
        p = matched.get(d.device_id)
        pos = _vec(p.get("head_position")) if p else None
        fwd = _vec(p.get("head_forward")) if p else None
        hb_ms = (p or {}).get("last_heartbeat")
        hb_age = (now - hb_ms / 1000.0) if hb_ms else None
        pu_ms = (p or {}).get("position_updated_at")
        pos_age = (now - pu_ms / 1000.0) if pu_ms else None
        alive = hb_age is not None and hb_age <= HEARTBEAT_ALIVE_SECONDS

        if socket_state != "running":
            state = "no_socket" if d.status == DeviceStatus.ONLINE else "offline"
        elif pos is not None:
            state = "live" if (pos_age is not None and pos_age <= STALE_SECONDS) else "stale"
        elif alive:
            state = "no_pos"
        elif d.status == DeviceStatus.ONLINE:
            state = "no_app"
        else:
            state = "offline"

        s = status.get(d.connection_string) or {}
        battery = s.get("battery") or (d.battery if getattr(d, "battery", 0) else None)
        temp = s.get("temperature") or (d.temperature if getattr(d, "temperature", 0) else None)
        lang = (p or {}).get("language")
        chapter = (p or {}).get("chapter")
        m = _TIME_RE.search(str((p or {}).get("message") or ""))
        rows.append({
            "id": d.device_id,
            "name": d.display_name,
            "ip": d.connection_string if d.ip else "",
            "adb_text": ADB_TEXT.get(d.status, str(getattr(d.status, "value", d.status))),
            "state": state,
            "pos": pos, "fwd": fwd,
            "pos_age": round(pos_age, 1) if pos_age is not None else None,
            "hb_age": round(hb_age, 1) if hb_age is not None else None,
            "chapter": chapter if (chapter is not None and chapter != -1) else None,
            "language": {0: "中文", 1: "英文"}.get(lang),
            "story_time": m.group(1) if m else "",
            "battery": int(battery) if battery else None,
            "charging": bool(s.get("is_charging", getattr(d, "is_charging", False))),
            "temperature": float(temp) if temp else None,
            "height": _headset_height(p),
            "mruk": _mruk_visualization(p),
        })
    return rows


# ----------------------------------------------------------------------
# 介面
# ----------------------------------------------------------------------

def _render_map_settings(room):
    """場地範圍設定（寫回 Room）。放在 fragment 外，避免每 2 秒刷新打斷輸入。"""
    rid = room.room_id
    keys = {"w": f"map_w_{rid}", "d": f"map_d_{rid}", "ox": f"map_ox_{rid}", "oz": f"map_oz_{rid}"}
    current = {"w": float(room.map_width), "d": float(room.map_depth),
               "ox": float(room.map_origin_x), "oz": float(room.map_origin_z)}

    # 輸入框的值一律由 session_state 管：
    #   • 第一次顯示 → 帶入房間目前的值
    #   • 自動框選後 → 用 pending 在「畫輸入框之前」同步，避免輸入框還停在舊值、
    #     使用者一按儲存就把剛框好的範圍蓋回去
    pending = st.session_state.pop(f"map_pending_{rid}", None)
    for k, sk in keys.items():
        if pending is not None:
            st.session_state[sk] = pending[k]
        elif sk not in st.session_state:
            st.session_state[sk] = current[k]

    def _save(vals) -> bool:
        room.map_width, room.map_depth = vals["w"], vals["d"]
        room.map_origin_x, room.map_origin_z = vals["ox"], vals["oz"]
        return st.session_state.room_registry.update_room(room)

    with st.popover("⚙️ 場地範圍", use_container_width=True):
        st.markdown("**地圖對應的實際場地**")
        st.caption("座標使用 App 空間校正後的 x / z（公尺）。地圖中心 = 原點；超出範圍的設備會貼在邊上並加紅框。")
        c1, c2 = st.columns(2)
        c1.number_input("寬（x，公尺）", 1.0, 100.0, step=0.5, key=keys["w"])
        c2.number_input("深（z，公尺）", 1.0, 100.0, step=0.5, key=keys["d"])
        c3, c4 = st.columns(2)
        c3.number_input("原點 x", -100.0, 100.0, step=0.5, key=keys["ox"])
        c4.number_input("原點 z", -100.0, 100.0, step=0.5, key=keys["oz"])

        b1, b2 = st.columns(2)
        if b1.button("💾 儲存", key=f"map_save_{rid}", use_container_width=True, type="primary"):
            vals = {k: float(st.session_state[sk]) for k, sk in keys.items()}
            if _save(vals):
                st.toast("✅ 已更新場地範圍")
                st.rerun()
            else:
                st.error("儲存失敗")
        if b2.button("📍 依目前位置自動框選", key=f"map_fit_{rid}", use_container_width=True,
                     help="用目前回報位置的設備算出範圍（四周各留 1 公尺），並直接套用"):
            _, players = fetch_players(room)
            pts = [v for v in (_vec(p.get("head_position")) for p in players) if v]
            if not pts:
                st.warning("目前沒有任何設備回報位置，無法自動框選。")
            else:
                xs, zs = [p["x"] for p in pts], [p["z"] for p in pts]
                half = lambda v: round(v * 2) / 2  # noqa: E731  四捨五入到 0.5 m
                vals = {"ox": half((min(xs) + max(xs)) / 2), "oz": half((min(zs) + max(zs)) / 2),
                        "w": max(2.0, half(max(xs) - min(xs) + 2)), "d": max(2.0, half(max(zs) - min(zs) + 2))}
                if _save(vals):
                    st.session_state[f"map_pending_{rid}"] = vals
                    st.toast(f"✅ 已框選並套用 {vals['w']:g} × {vals['d']:g} m")
                    st.rerun()
                else:
                    st.error("儲存失敗")


def _height_text(h: dict, key: str) -> str:
    """頭盔離地高度：未回報（舊版 App）→ —；頭盔沒在追蹤（沒戴上）→ 未追蹤。"""
    if not h or not h.get("reported"):
        return "—"
    if not h.get("tracking_valid"):
        return "未追蹤"
    return "—" if h.get(key) is None else f"{h[key]:.2f} m"


def _mruk_text(m: Optional[dict]) -> str:
    if not m:
        return "—"
    if m["status"] == "error":
        return f"錯誤（{m['error'] or '未知'}）"
    if not m["requested"]:
        return "隱藏"
    if m["visible"]:
        return f"顯示中 · {m['mesh_count'] or 0} 個網格"
    return "準備顯示中…" if m["ready"] else "等待 MRUK 房間載入…"


def _detail_rows(r: dict) -> List[Tuple[str, str]]:
    def ago(sec):
        if sec is None:
            return "—"
        return "剛剛" if sec < 2 else (f"{int(sec)} 秒前" if sec < 60 else f"{int(sec // 60)} 分前")
    return [
        ("電量", "—" if r["battery"] is None else f"{r['battery']}%{' ⚡' if r['charging'] else ''}"),
        ("溫度", "—" if r["temperature"] is None else f"{r['temperature']:.1f}°C"),
        ("章節", "—" if r["chapter"] is None else str(r["chapter"])),
        ("語言", r["language"] or "—"),
        ("劇情時間", r["story_time"] or "—"),
        ("位置 (x, z)", f"{r['pos']['x']:.2f}, {r['pos']['z']:.2f} m" if r["pos"] else "—"),
        ("最後回報", ago(r["hb_age"])),
        ("ADB", r["adb_text"]),
        ("離地（MRUK 地面）", _height_text(r["height"], "mruk_m")),
        ("離地（系統地面）", _height_text(r["height"], "system_m")),
        ("MRUK 藍空間", _mruk_text(r["mruk"])),
    ]


_HINT = {
    "stale": "位置一段時間沒更新：App 可能卡住、頭盔被拿下或網路不穩。",
    "no_pos": "App 有連上房間伺服器，但沒有回報位置（可能是舊版 App 或尚未完成空間校正）。",
    "no_app": "ADB 連得上，但 App 沒連上房間伺服器：確認 App 已開啟、伺服器 IP/Port 一致。",
    "no_socket": "房間伺服器未啟動，因此拿不到位置。",
    "offline": "ADB 連不上：設備可能睡著、關機，或不在同一個網路。可先到設備管理按「一鍵連接」。",
}


def _render_action_panel(room, device, row, on_monitor):
    sel_key = f"room_map_sel_{room.room_id}"
    with st.container(border=True):
        top_l, top_r = st.columns([4, 1])
        top_l.markdown(f"#### {STATE_ICON[row['state']]} {device.display_name}")
        if top_r.button("✕", key=f"map_close_{room.room_id}", help="取消選取（也可再點一次地圖上的設備，或按 Esc）"):
            st.session_state[sel_key] = None
            st.rerun(scope="fragment")
        st.caption(f"{STATE_TEXT[row['state']]} · {row['ip'] or '沒有 IP'}")
        if row["state"] in _HINT:
            st.caption(f"💡 {_HINT[row['state']]}")

        details = _detail_rows(row)
        for i in range(0, len(details), 2):
            cols = st.columns(2)
            for col, (k, v) in zip(cols, details[i:i + 2]):
                col.markdown(f"<div style='font-size:.78rem;opacity:.6'>{k}</div>"
                             f"<div style='font-weight:600;margin-bottom:.35rem'>{v}</div>",
                             unsafe_allow_html=True)

        st.divider()
        online = device.is_online
        if st.button("⚡ 執行動作", key=f"map_act_{device.device_id}", use_container_width=True,
                     type="primary", disabled=not online):
            st.session_state[f'execute_action_room_{device.device_id}'] = room.room_id
            st.session_state[f'show_room_view_{room.room_id}'] = False
            st.session_state[f'execute_action_on_{device.device_id}'] = True
            st.rerun()
        if st.button("📺 監看設備", key=f"map_mon_{device.device_id}", use_container_width=True,
                     disabled=not online):
            ok, msg = on_monitor(device, room) if on_monitor else (False, "未提供監看功能")
            (st.toast if ok else st.error)(("✅ " if ok else "❌ ") + msg)
        if not online:
            st.caption("設備沒有 ADB 連線，無法執行動作或監看。")

        confirm_key = f"map_confirm_remove_{device.device_id}"
        if not st.session_state.get(confirm_key):
            if st.button("🚪 移出房間", key=f"map_rm_{device.device_id}", use_container_width=True):
                st.session_state[confirm_key] = True
                st.rerun(scope="fragment")
        else:
            st.warning(f"確定把 **{device.display_name}** 移出這個房間？")
            c1, c2 = st.columns(2)
            if c1.button("確定移出", key=f"map_rm_yes_{device.device_id}", use_container_width=True, type="primary"):
                ok, msg = st.session_state.room_registry.remove_device_from_room(room.room_id, device.device_id)
                st.session_state.pop(confirm_key, None)
                if ok:
                    st.session_state[sel_key] = None
                    st.toast(f"✅ {msg}")
                    st.rerun()
                else:
                    st.error(f"❌ {msg}")
            if c2.button("取消", key=f"map_rm_no_{device.device_id}", use_container_width=True):
                st.session_state.pop(confirm_key, None)
                st.rerun(scope="fragment")


def _render_empty_panel(rows):
    counts = {}
    for r in rows:
        counts[r["state"]] = counts.get(r["state"], 0) + 1
    lines = "".join(
        f"<div style='display:flex;justify-content:space-between;padding:.2rem 0'>"
        f"<span>{STATE_ICON[s]} {STATE_TEXT[s]}</span><b>{counts[s]}</b></div>"
        for s in ("live", "stale", "no_pos", "no_app", "no_socket", "offline") if counts.get(s)
    )
    with st.container(border=True):
        st.markdown("#### 👆 選一台設備")
        st.caption("在地圖或下方清單**點一下**設備，這裡會出現詳細資訊與操作。滑鼠移過去可以先看小卡片。")
        if lines:
            st.markdown(f"<div style='font-size:.9rem;margin-top:.4rem'>{lines}</div>", unsafe_allow_html=True)


@st.fragment(run_every="2s")
def _map_fragment(room_id: str, on_monitor, alias_resolver):
    room = st.session_state.room_registry.get_room(room_id)
    if not room:
        return
    devices = st.session_state.room_registry.get_room_devices(room.room_id, st.session_state.device_registry)
    devices.sort(key=lambda d: d.sort_order)

    socket_state, players = fetch_players(room)
    rows = build_device_rows(room, devices, socket_state, players, alias_resolver)
    row_by_id = {r["id"]: r for r in rows}
    dev_by_id = {d.device_id: d for d in devices}

    # 先處理元件回傳的點選（在畫元件之前，讓這次重繪就帶上新的選取狀態）
    sel_key, comp_key, ts_key = (f"room_map_sel_{room_id}", f"room_map_{room_id}", f"room_map_ts_{room_id}")
    clicked = st.session_state.get(comp_key)
    if isinstance(clicked, dict) and clicked.get("ts") != st.session_state.get(ts_key):
        st.session_state[ts_key] = clicked.get("ts")
        st.session_state[sel_key] = clicked.get("device_id")
    selected = st.session_state.get(sel_key)
    if selected and selected not in dev_by_id:
        selected = st.session_state[sel_key] = None

    unmatched = max(0, len(players) - sum(1 for r in rows if r["hb_age"] is not None))
    if unmatched:
        st.caption(f"ℹ️ 另有 {unmatched} 台不在這個房間清單內的設備連上了房間伺服器（未顯示）。")

    left, right = st.columns([5, 2.4], gap="medium")
    with left:
        _map_component(
            data={
                "room": {"width": room.map_width, "depth": room.map_depth,
                         "origin_x": room.map_origin_x, "origin_z": room.map_origin_z},
                "socket": socket_state,
                "selected": selected,
                "stale_seconds": STALE_SECONDS,
                "devices": rows,
            },
            key=comp_key, default=None,
        )
    with right:
        if selected:
            _render_action_panel(room, dev_by_id[selected], row_by_id[selected], on_monitor)
        else:
            _render_empty_panel(rows)


def render_room_device_map(room, room_devices, on_monitor: Optional[Callable] = None,
                           alias_resolver: Optional[Callable] = None):
    """房間視圖的設備區塊：地圖 + 操作面板。"""
    st.markdown("### 🗺️ 房間設備地圖")
    head_l, head_r = st.columns([5, 2.4], gap="medium", vertical_alignment="center")
    with head_l:
        st.caption("即時顯示每台 Quest 在場地中的位置（每 2 秒更新）。**滑過**設備看詳情，**點一下**進行操作。")
    with head_r:
        _render_map_settings(room)

    if not room_devices:
        st.info("📭 房間內沒有設備，點擊上方「➕ 管理設備」加入。")
        return
    _map_fragment(room.room_id, on_monitor, alias_resolver)
