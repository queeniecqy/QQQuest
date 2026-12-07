"""
展覽房間頁面（Unity ExhibitionTemplate 專用）

微調的數值都是「相對於 Unity 場景原始位置」：0 / 0 / 0、縮放 1 就是沒有調整。
畫面上的值先存在 session_state 的草稿裡；「傳送」送到頭顯、「保存」寫成 JSON。
"""
import copy
import json

import streamlit as st

st.set_page_config(page_title="展覽房間 - QQQuest", page_icon="🖼️", layout="wide")

from utils.init import init_all

if not init_all():
    st.stop()

from core import exhibition
from core.exhibition import ExhibitionStore

ROOMS_PAGE = "pages/2_🏠_房間管理.py"
WHOLE = "整件作品"


# --------------------------------------------------------------------------
# 草稿（session_state）
# --------------------------------------------------------------------------

class Draft:
    """單一房間目前在畫面上編輯的設定。"""

    def __init__(self, room):
        self.room = room
        self.store = ExhibitionStore(room.room_id)
        self.key = f"exh_draft_{room.room_id}"
        if self.key not in st.session_state:
            name, layout = self.store.load_active()
            st.session_state[self.key] = {"name": name, "layout": layout, "saved": copy.deepcopy(layout), "gen": 0}
        self.state = st.session_state[self.key]

    @property
    def layout(self):
        return self.state["layout"]

    @property
    def dirty(self) -> bool:
        return exhibition.clean_layout(self.layout) != self.state["saved"]

    def replace(self, name, layout, saved=None):
        """換成另一份設定。gen 是 widget key 的一部分，遞增後所有輸入框會重新讀值。"""
        self.state.update(name=name, layout=layout, gen=self.state["gen"] + 1)
        if saved is not None:
            self.state["saved"] = copy.deepcopy(saved)

    def refresh_widgets(self):
        self.state["gen"] += 1

    def wkey(self, *parts) -> str:
        return "|".join(["exh", self.room.room_id, str(self.state["gen"]), *map(str, parts)])

    @property
    def live_key(self) -> str:
        return f"exh_live_{self.room.room_id}"

    def send(self, quiet: bool = False) -> bool:
        ok, resp = exhibition.send_layout(self.room, exhibition.clean_layout(self.layout))
        if not ok:
            notify(f"❌ 傳送失敗：{resp.get('message', '未知錯誤')}")
        elif not quiet:
            sent = resp.get("sent", [])
            notify(f"📤 已傳送給 {len(sent)} 台設備" if sent else "📤 目前沒有設備連線，連線後會自動套用")
        return ok

    def changed(self):
        """數值改變後呼叫：開啟「即時傳送」時立刻送出。"""
        if st.session_state.get(self.live_key):
            self.send(quiet=True)


def notify(msg: str):
    """callback 裡不能直接畫東西，先存起來等下次 render 再顯示。"""
    st.session_state.setdefault("exh_toasts", []).append(msg)


def show_notifications():
    for msg in st.session_state.pop("exh_toasts", []):
        st.toast(msg)


# --------------------------------------------------------------------------
# 微調輸入元件
# --------------------------------------------------------------------------

def sticky_selectbox(container, label: str, options: list, state_key: str, **kwargs):
    """
    選項或顯示文字改變時不會跳回第一項的 selectbox。

    Streamlit 的選單只要選項內容一變（頭顯上下線、作品標題更新）就會重置成第一項，
    使用者會在不知情的情況下改到別的作品或所有設備，所以自己記住選了哪一個。
    """
    current = st.session_state.get(state_key)
    choice = container.selectbox(label, options, index=options.index(current) if current in options else 0, **kwargs)
    st.session_state[state_key] = choice
    return choice


AXIS_HELP = {
    "position": {"x": "左右", "y": "上下", "z": "前後"},
    "rotation": {"x": "前後傾斜", "y": "水平轉向", "z": "左右傾斜"},
}


def pose_editor(draft: Draft, container: dict, name: str, with_scale: bool):
    """編輯 container[name] 的位置（cm）/ 旋轉（度）/ 縮放。沒調整過的項目不會寫進設定檔。"""
    pose = container.get(name) or exhibition.new_pose(with_scale)

    def on_change(field, axis, key):
        target = container.setdefault(name, exhibition.new_pose(with_scale))
        value = st.session_state[key]
        if field == "scale":
            target["scale"] = value
        else:
            target[field][axis] = value / 100.0 if field == "position" else value
        draft.changed()

    def on_reset():
        container[name] = exhibition.new_pose(with_scale)
        draft.refresh_widgets()
        draft.changed()

    for field, title, unit, step, fmt in (
        ("position", "位置", "cm", 1.0, "%.1f"),
        ("rotation", "旋轉", "度", 0.5, "%.1f"),
    ):
        cols = st.columns(3)
        for col, axis in zip(cols, "xyz"):
            key = draft.wkey(name, field, axis)
            value = pose[field][axis] * (100.0 if field == "position" else 1.0)
            # 初始值放 session_state 而不是 value=：value 會隨設定改變，Streamlit 會當成新的輸入框而漏掉輸入
            st.session_state.setdefault(key, round(float(value), 4))
            col.number_input(
                f"{title} {axis.upper()}（{unit}）{AXIS_HELP[field][axis]}",
                step=step, format=fmt, key=key, on_change=on_change, args=(field, axis, key),
            )

    cols = st.columns(3)
    if with_scale:
        key = draft.wkey(name, "scale")
        st.session_state.setdefault(key, min(10.0, max(0.05, float(pose["scale"]))))
        cols[0].number_input("縮放（倍）", min_value=0.05, max_value=10.0, step=0.01,
                             format="%.2f", key=key, on_change=on_change, args=("scale", None, key))
    cols[2].markdown("<div style='height:1.75rem'></div>", unsafe_allow_html=True)
    cols[2].button("↩️ 歸零", key=draft.wkey(name, "reset"), on_click=on_reset, use_container_width=True)


def pose_summary(pose: dict) -> dict:
    p, r = pose["position"], pose["rotation"]
    return {
        "位置 (cm)": "  ".join(f"{p[a] * 100:.1f}" for a in "xyz"),
        "旋轉 (度)": "  ".join(f"{r[a]:.1f}" for a in "xyz"),
        "縮放": f"{pose.get('scale', 1.0):.2f}",
    }


# --------------------------------------------------------------------------
# 頁面區塊
# --------------------------------------------------------------------------

def create_room_form():
    st.info("還沒有展覽房間。建立一個，就可以開始控制 ExhibitionTemplate。")
    with st.form("create_exhibition_room"):
        name = st.text_input("房間名稱", value="展覽模板")
        c1, c2 = st.columns(2)
        ip = c1.text_input("Socket Server IP", value=exhibition.lan_ip(), help="這台電腦在區網中的 IP，頭顯會連到這裡")
        port = c2.number_input("Port", min_value=1, max_value=65535, value=exhibition.DEFAULT_PORT)
        package = st.text_input("App package", value=exhibition.DEFAULT_PACKAGE, help="Unity Player Settings 裡的 Package Name")
        if not st.form_submit_button("建立展覽房間", type="primary"):
            return
    room = st.session_state.room_registry.create_room(
        name=name.strip(), socket_ip=ip.strip(), socket_port=int(port),
        room_type=exhibition.ROOM_TYPE, game_package=package.strip(),
    )
    if not room:
        st.error("建立失敗，房間名稱可能已經存在")
        return
    st.session_state["exhibition_room_id"] = room.room_id
    st.rerun()   # 重新整理時 init_all() 會啟動 Socket Server


def known_devices(room) -> dict:
    """連線中的設備 device_id -> 顯示名稱（能用 IP 對到設備管理裡的代號就用代號）。"""
    return st.session_state.get(f"exh_devices_{room.room_id}", {})


@st.fragment(run_every="3s")
def status_panel(room):
    manager = st.session_state.socket_server_manager
    if not room.socket_ip or not room.socket_port:
        st.error("這個房間沒有設定 Socket Server，請到「房間管理 → 編輯房間」填入 IP 和 Port。")
        return
    ok, resp = exhibition.get_status(room)
    if not ok:
        c1, c2 = st.columns([4, 1])
        c1.error(f"🔴 Socket Server 未運行（{room.socket_ip}:{room.socket_port}）：{resp.get('message', '')}")
        if c2.button("▶️ 啟動", use_container_width=True, key=f"exh_start_{room.room_id}"):
            success, msg = manager.restart_server(room.room_id, room.name, room.socket_ip, room.socket_port)
            st.toast("✅ 已啟動" if success else f"❌ {msg}")
        return

    by_ip = {d.ip: d for d in st.session_state.device_registry.get_all_devices() if d.ip}
    names, parts = {}, []
    for d in resp.get("devices", []):
        reg = by_ip.get(d.get("address"))
        label = reg.display_name if reg else d["device_id"]
        names[d["device_id"]] = label
        if d.get("missing_textures"):
            parts.append(f"🟠 {label}（缺 {len(d['missing_textures'])} 張貼圖）")
        elif d.get("applied_revision") == resp.get("revision"):
            parts.append(f"🟢 {label}（已套用）")
        else:
            parts.append(f"🟡 {label}（套用中）")

    key = f"exh_devices_{room.room_id}"
    if st.session_state.get(key) != names:
        st.session_state[key] = names
        st.rerun(scope="app")   # 設備上下線時，讓「單台補正」的選單跟著更新
    st.caption(f"🟢 Socket Server {room.socket_ip}:{room.socket_port}　｜　" +
               ("　".join(parts) if parts else "還沒有頭顯連線"))


def toolbar(draft: Draft):
    store, saves = draft.store, draft.store.list_layouts()
    with st.container(border=True):
        c1, c2, c3, c4 = st.columns([3, 2, 2, 2], vertical_alignment="bottom")
        name = c1.text_input("設定名稱", value=draft.state["name"] or "預設", key=draft.wkey("name"))
        if c2.button("💾 保存 JSON" + ("（有未保存的修改）" if draft.dirty else ""), type="primary", use_container_width=True):
            try:
                saved_name = store.save(name, draft.layout)
            except (ValueError, OSError) as e:
                st.error(f"保存失敗：{e}")
            else:
                draft.state.update(name=saved_name, saved=exhibition.clean_layout(draft.layout))
                notify(f"💾 已保存「{saved_name}」，之後設備連線會自動套用這份設定")
                draft.send(quiet=True)
                st.rerun()
        c3.button("📤 傳送到頭顯", use_container_width=True, on_click=draft.send)
        c4.toggle("即時傳送", key=draft.live_key, help="每次修改數值就立刻送到頭顯，方便戴著頭顯邊看邊調")

        with st.expander("📂 載入 / 匯出 / 刪除設定"):
            if saves:
                c1, c2, c3 = st.columns([4, 2, 2], vertical_alignment="bottom")
                pick = c1.selectbox("已保存的設定", saves, index=saves.index(draft.state["name"]) if draft.state["name"] in saves else 0)
                if c2.button("載入並傳送", use_container_width=True):
                    try:
                        layout = store.load(pick)
                        store.save(pick, layout)   # 同時設為目前生效的設定
                    except (ValueError, OSError) as e:
                        st.error(f"載入失敗：{e}")
                    else:
                        draft.replace(pick, layout, saved=layout)
                        draft.send()
                        st.rerun()
                with c3.popover("🗑️ 刪除", use_container_width=True):
                    st.write(f"確定刪除「{pick}」？")
                    if st.button("確定刪除", type="primary"):
                        store.delete(pick)
                        st.rerun()
            else:
                st.caption("還沒有保存過任何設定。")

            st.download_button("⬇️ 匯出目前的 JSON", file_name=f"{store.safe_name(name) or 'layout'}.json", mime="application/json",
                               data=json.dumps(exhibition.clean_layout(draft.layout), ensure_ascii=False, indent=2))
            upload = st.file_uploader("匯入 JSON（只會載入到畫面上，確認後再按保存）", type="json", key=draft.wkey("import"))
            if upload is not None:
                try:
                    layout = exhibition.clean_layout(json.loads(upload.getvalue().decode("utf-8-sig")))
                except (ValueError, AttributeError) as e:
                    st.error(f"匯入失敗：{e}")
                else:
                    draft.replace(store.safe_name(upload.name.rsplit(".", 1)[0]), layout)
                    notify("已匯入，確認後請按「保存 JSON」")
                    st.rerun()


def exhibition_tab(draft: Draft):
    st.caption("移動整個展場。位置以展場自己的方向為準，旋轉以展場中心（對位後的地板中心）為軸。")
    ex = draft.layout["exhibition"]
    names = {**{i: i for i in ex["devices"]}, **known_devices(draft.room)}
    # 選過的設備就算暫時離線也留在選單裡，避免跳回「全部設備」
    scope_key = f"exh_scope_{draft.room.room_id}"
    selected = st.session_state.get(scope_key)
    if selected not in (None, "all"):
        names.setdefault(selected, selected)
    choice = sticky_selectbox(
        st, "調整對象", ["all", *names], scope_key,
        format_func=lambda i: "全部設備" if i == "all" else f"只補正 {names.get(i, i)}（疊加在「全部設備」之上）",
        help="每台頭顯的空間定位可能有些微誤差，可以個別補正",
    )
    if choice == "all":
        pose_editor(draft, ex, "all", with_scale=False)
    else:
        pose_editor(draft, ex["devices"], choice, with_scale=False)


def works_tab(draft: Draft):
    catalog = draft.store.catalog()
    if not catalog:
        st.warning("還沒有作品清單，請先讓一台頭顯連線。")
        return
    groups = sorted({w["path"].split("/")[0] for w in catalog})
    group = st.radio("組別", groups, horizontal=True, format_func=lambda g: g.replace("group", "Group "),
                     key=f"exh_group_{draft.room.room_id}", label_visibility="collapsed")
    works = {w["path"]: w for w in catalog if w["path"].startswith(group + "/")}

    def work_label(path):
        title = works[path].get("title")
        return path.split("/", 1)[1] + (f"　{title}" if title else "")

    c1, c2 = st.columns([3, 2])
    path = sticky_selectbox(c1, "作品", list(works), f"exh_work_{draft.room.room_id}_{group}", format_func=work_label)
    part = sticky_selectbox(c2, "調整範圍", [WHOLE, *works[path].get("parts", [])], f"exh_part_{draft.room.room_id}_{path}",
                            help="可以只移動說明牌，或只移動展板")

    left, right = st.columns([3, 2], gap="large")
    with left:
        st.markdown("**位置 / 旋轉 / 縮放**")
        pose_editor(draft, draft.layout["targets"], path if part == WHOLE else f"{path}/{part}", with_scale=True)
    with right:
        st.markdown("**貼圖**")
        texture_editor(draft, path, works[path])

    adjusted = {t: p for t, p in exhibition.clean_layout(draft.layout)["targets"].items() if t.startswith(group + "/")}
    if adjusted:
        st.markdown(f"**{group.replace('group', 'Group ')} 已調整的項目**")
        st.dataframe([{"項目": t.split("/", 1)[1], **pose_summary(p)} for t, p in sorted(adjusted.items())],
                     hide_index=True, use_container_width=True)


def texture_editor(draft: Draft, path: str, work: dict):
    has_label = any(p.startswith("說明牌") for p in work.get("parts", []))
    slot = st.radio("貼圖位置", [s for s in exhibition.TEXTURE_SLOTS if s == "board" or has_label], horizontal=True,
                    format_func=exhibition.TEXTURE_SLOTS.get, key=f"exh_slot_{path}", label_visibility="collapsed")
    current = draft.layout["textures"].get(path, {}).get(slot)
    if current:
        img = draft.store.texture_path(current["file"])
        if img.exists():
            st.image(str(img), width=220, caption=current.get("source") or current["file"])
        else:
            st.warning("這台電腦上找不到這張貼圖的檔案，請重新上傳。")
    else:
        st.caption("目前使用 Unity 專案裡原本的貼圖。")

    fit = st.checkbox("依圖片比例調整板子大小", value=current["fit"] if current else True, key=draft.wkey("fit", path, slot))
    upload = st.file_uploader("更換貼圖（PNG / JPG）", type=["png", "jpg", "jpeg"], key=draft.wkey("upload", path, slot))

    c1, c2 = st.columns(2)
    if c1.button("📦 推送到頭顯", type="primary", use_container_width=True, disabled=upload is None and not current):
        try:
            file = draft.store.add_texture(upload.getvalue()) if upload else current["file"]
        except Exception as e:   # Pillow 對壞檔會丟各種例外
            st.error(f"圖片無法讀取：{e}")
            return
        source = upload.name if upload else current.get("source", "")
        draft.layout["textures"].setdefault(path, {})[slot] = {"file": file, "fit": fit, "source": source}
        push_and_send(draft, [file])
        if upload:
            draft.refresh_widgets()
        st.rerun()
    if c2.button("↩️ 還原", use_container_width=True, disabled=not current):
        draft.layout["textures"][path].pop(slot, None)
        if not draft.layout["textures"][path]:
            draft.layout["textures"].pop(path)
        draft.refresh_widgets()
        draft.send()
        st.rerun()


def room_devices(room) -> list:
    return st.session_state.room_registry.get_room_devices(room.room_id, st.session_state.device_registry)


def package_of(room) -> str:
    return room.game_package or exhibition.DEFAULT_PACKAGE


def push_and_send(draft: Draft, files: list):
    """先用 ADB 把貼圖推到房間內每台頭顯，再透過 socket 通知套用。"""
    paths = [p for p in (draft.store.texture_path(f) for f in files) if p.exists()]
    devices = room_devices(draft.room)
    if not devices:
        notify("⚠️ 房間裡還沒有設備，貼圖沒有推送。請到「房間管理 → 管理設備」加入頭顯")
    with st.spinner("正在推送貼圖到頭顯…"):
        for name, ok, msg in exhibition.for_each_device(
                devices, lambda serial: exhibition.push_textures(serial, package_of(draft.room), paths)):
            notify(f"{'✅' if ok else '❌'} {name}：{msg}")
    draft.send()


def devices_tab(draft: Draft):
    room, devices = draft.room, room_devices(draft.room)
    if not devices:
        st.info("房間裡還沒有設備。")
    else:
        st.caption("房間內的設備：" + "、".join(d.display_name for d in devices))
    if st.button("➕ 到房間管理加入設備"):
        st.session_state[f"show_manage_devices_{room.room_id}"] = True
        st.switch_page(ROOMS_PAGE)

    server_ip = exhibition.server_ip_for_device(room)
    c1, c2 = st.columns(2)
    with c1.container(border=True):
        st.markdown("**🚀 啟動 App**")
        st.caption(f"在每台頭顯重新啟動 `{package_of(room)}`，並告訴它後台位址 `{server_ip}:{room.socket_port}`。"
                   "頭顯會記住位址，之後直接從頭顯選單開 App 也會自動連線。")
        if st.button("啟動全部頭顯的 App", disabled=not devices, use_container_width=True):
            for name, ok, msg in exhibition.for_each_device(
                    devices, lambda serial: exhibition.launch_app(serial, package_of(room), server_ip, room.socket_port)):
                (st.success if ok else st.error)(f"{name}：{msg}")
    with c2.container(border=True):
        files = exhibition.layout_textures(exhibition.clean_layout(draft.layout))
        st.markdown("**📦 補傳貼圖**")
        st.caption(f"目前的設定用到 {len(files)} 張貼圖。新加入的頭顯，或狀態顯示「缺貼圖」時使用；已經有的會自動略過。")
        if st.button("推送全部貼圖", disabled=not devices or not files, use_container_width=True):
            push_and_send(draft, files)
            st.rerun()


# --------------------------------------------------------------------------

def main():
    st.title("🖼️ 展覽房間")
    show_notifications()

    rooms = {r.room_id: r for r in st.session_state.room_registry.get_all_rooms() if exhibition.is_exhibition_room(r)}
    if not rooms:
        create_room_form()
        return
    ids = list(rooms)
    if st.session_state.get("exhibition_room_id") not in rooms:
        st.session_state["exhibition_room_id"] = ids[0]
    if len(rooms) > 1:
        current = st.session_state["exhibition_room_id"]
        st.session_state["exhibition_room_id"] = st.selectbox("房間", ids, index=ids.index(current), format_func=lambda i: rooms[i].name)
    room = rooms[st.session_state["exhibition_room_id"]]

    draft = Draft(room)
    status_panel(room)
    toolbar(draft)
    tab1, tab2, tab3 = st.tabs(["🏛️ 展場位置", "🖼️ 作品", "📱 設備"])
    with tab1:
        exhibition_tab(draft)
    with tab2:
        works_tab(draft)
    with tab3:
        devices_tab(draft)


main()
