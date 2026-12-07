#!/usr/bin/env node
/**
 * 展覽房間 Socket Server（Unity ExhibitionTemplate 專用）
 *
 * 用法與 room_socket_server.js 相同：
 *   node exhibition_socket_server.js <room_id> <room_name> [ip] [port]
 *
 * 協定：TCP，一行一個 JSON（UTF-8，\n 結尾）
 *
 *   Unity → server
 *     identify            { device_id }
 *     heartbeat           { heartbeat: { device_id } }
 *     exhibition_state    { exhibition_state: { device_id, package, app_version, works: [{ path, title, artist, parts }] } }
 *     exhibition_applied  { exhibition_applied: { device_id, revision, missing_textures } }
 *   server → Unity
 *     update              心跳回應
 *     exhibition_layout   { exhibition_layout: { revision, position, rotation, targets: [...], textures: [...] } }
 *
 *   後台（Python）→ server，格式為 { type, data }，回應 { type: 'command_response', success, ... }
 *     exhibition_set_layout  data: { layout }   更新目前設定並立即送給所有連線中的設備
 *     exhibition_status      連線中的設備、作品清單、目前設定版本
 *
 * 設備一連上就會自動收到目前的設定。server 啟動時的設定來自 data/exhibition/<room_id>/active.json
 * （後台按「保存」時寫入），所以重開後不用再手動傳一次。
 */

const net = require('net');
const path = require('path');
const fs = require('fs');

const [roomId, roomName, socketIp = '0.0.0.0', portArg] = process.argv.slice(2);
const socketPort = parseInt(portArg, 10) || 3100;
if (!roomId || !roomName) {
    console.error('用法: node exhibition_socket_server.js <room_id> <room_name> [ip] [port]');
    process.exit(1);
}

const MAX_LINE_BYTES = 1024 * 1024;
const HEARTBEAT_TIMEOUT_MS = 15000;
const dataDir = path.join(__dirname, '..', 'data', 'exhibition', roomId);
const ACTIVE_FILE = path.join(dataDir, 'active.json');
const CATALOG_FILE = path.join(dataDir, 'catalog.json');

const log = (msg) => console.log(`[${new Date().toISOString()}] ${msg}`);

function readJson(file) {
    try {
        return JSON.parse(fs.readFileSync(file, 'utf8'));
    } catch (e) {
        if (e.code !== 'ENOENT') log(`⚠️ 讀取 ${path.basename(file)} 失敗: ${e.message}`);
        return null;
    }
}

// --------------------------------------------------------------------------
// 狀態
// --------------------------------------------------------------------------

const devices = new Map();   // device_id -> { device_id, socket, address, connected_at, last_seen, ... }
let layout = readJson(ACTIVE_FILE) || {};
let revision = 1;

// --------------------------------------------------------------------------
// 設定 → 單一設備的訊息
// --------------------------------------------------------------------------

const num = (v, fallback = 0) => (typeof v === 'number' && Number.isFinite(v) ? v : fallback);
const vec = (v) => ({ x: num(v && v.x), y: num(v && v.y), z: num(v && v.z) });
const add = (a, b) => ({ x: a.x + b.x, y: a.y + b.y, z: a.z + b.z });

function layoutFor(deviceId) {
    const ex = layout.exhibition || {};
    const all = ex.all || {};
    const own = (ex.devices || {})[deviceId] || {};   // 單台補正疊加在「全部」之上

    const textures = [];
    for (const [work, slots] of Object.entries(layout.textures || {})) {
        for (const [slot, t] of Object.entries(slots || {})) {
            if (t && t.file) textures.push({ work, slot, file: String(t.file), fit: t.fit !== false });
        }
    }
    return {
        message_type: 'exhibition_layout',
        exhibition_layout: {
            revision,
            position: add(vec(all.position), vec(own.position)),
            rotation: add(vec(all.rotation), vec(own.rotation)),
            targets: Object.entries(layout.targets || {}).map(([p, t]) => ({
                path: p,
                position: vec(t && t.position),
                rotation: vec(t && t.rotation),
                scale: num(t && t.scale, 1)
            })),
            textures
        }
    };
}

function sendJson(socket, data) {
    if (socket && socket.writable) socket.write(JSON.stringify(data) + '\n');
}

function sendLayout(device, reason) {
    sendJson(device.socket, layoutFor(device.device_id));
    log(`📤 設定 #${revision} → ${device.device_id}（${reason}）`);
}

// --------------------------------------------------------------------------
// 訊息處理
// --------------------------------------------------------------------------

function touchDevice(socket, deviceId) {
    let d = devices.get(deviceId);
    if (!d || d.socket !== socket) {
        if (d) d.socket.destroy();   // 同一台重連，舊連線作廢
        d = {
            device_id: deviceId,
            socket,
            address: (socket.remoteAddress || '').replace(/^::ffff:/, ''),
            connected_at: Date.now(),
            applied_revision: 0,
            missing_textures: []
        };
        devices.set(deviceId, d);
        log(`🥽 設備上線: ${deviceId} (${d.address})`);
    }
    d.last_seen = Date.now();
    return d;
}

function saveCatalog(works) {
    try {
        fs.mkdirSync(dataDir, { recursive: true });
        fs.writeFileSync(CATALOG_FILE, JSON.stringify(works, null, 2), 'utf8');
    } catch (e) {
        log(`⚠️ 寫入作品清單失敗: ${e.message}`);
    }
}

const deviceHandlers = {
    identify(socket, msg) {
        if (msg.device_id) touchDevice(socket, String(msg.device_id));
    },
    heartbeat(socket, msg) {
        if (!msg.heartbeat || !msg.heartbeat.device_id) return;
        touchDevice(socket, String(msg.heartbeat.device_id));
        sendJson(socket, { message_type: 'update', player_count: devices.size, timestamp: Date.now() });
    },
    exhibition_state(socket, msg) {
        const s = msg.exhibition_state;
        if (!s || !s.device_id) return;
        const d = touchDevice(socket, String(s.device_id));
        d.package = s.package;
        d.app_version = s.app_version;
        if (Array.isArray(s.works) && s.works.length) saveCatalog(s.works);
        sendLayout(d, '設備連線');
    },
    exhibition_applied(socket, msg) {
        const a = msg.exhibition_applied;
        if (!a || !a.device_id) return;
        const d = touchDevice(socket, String(a.device_id));
        d.applied_revision = num(a.revision);
        d.missing_textures = Array.isArray(a.missing_textures) ? a.missing_textures.map(String) : [];
        log(`✅ ${d.device_id} 已套用 #${d.applied_revision}${d.missing_textures.length ? ` 缺少貼圖 ${d.missing_textures.join(', ')}` : ''}`);
    }
};

const respond = (socket, success, extra) => sendJson(socket, Object.assign({ type: 'command_response', success }, extra));

const adminHandlers = {
    login(socket, msg) {
        sendJson(socket, { type: 'login_response', success: true, message: `Logged in as ${msg.device_id}` });
    },
    exhibition_set_layout(socket, msg) {
        const next = msg.data && msg.data.layout;
        if (!next || typeof next !== 'object' || Array.isArray(next)) {
            respond(socket, false, { message: '缺少 layout' });
            return;
        }
        layout = next;
        revision += 1;
        devices.forEach((d) => sendLayout(d, '後台傳送'));
        respond(socket, true, { message: `已送出 #${revision}`, revision, sent: Array.from(devices.keys()) });
    },
    exhibition_status(socket) {
        respond(socket, true, {
            revision,
            devices: Array.from(devices.values()).map(({ socket: _s, ...d }) => d)
        });
    }
};

function handleMessage(socket, msg) {
    if (!msg || typeof msg !== 'object') return;
    if (msg.message_type) {
        const h = deviceHandlers[msg.message_type];
        if (h) h(socket, msg);
        else log(`⚠️ 未知的設備訊息: ${msg.message_type}`);
        return;
    }
    const h = adminHandlers[msg.type];
    if (h) h(socket, msg);
    else respond(socket, false, { message: `展覽房間不支援此指令: ${msg.type}` });
}

// --------------------------------------------------------------------------
// TCP
// --------------------------------------------------------------------------

const server = net.createServer((socket) => {
    socket.setNoDelay(true);
    // 以 Buffer 累積、遇到換行才解碼：中文可能被切在兩個封包之間，逐封包 toString() 會變亂碼
    let buffer = Buffer.alloc(0);

    socket.on('data', (chunk) => {
        buffer = Buffer.concat([buffer, chunk]);
        let nl;
        while ((nl = buffer.indexOf(0x0a)) >= 0) {
            const line = buffer.subarray(0, nl).toString('utf8').trim();
            buffer = buffer.subarray(nl + 1);
            if (!line) continue;
            try {
                handleMessage(socket, JSON.parse(line));
            } catch (e) {
                log(`⚠️ 處理訊息失敗 (${socket.remoteAddress}): ${e.message}`);
            }
        }
        if (buffer.length > MAX_LINE_BYTES) {
            log(`⚠️ 單行資料過大，中斷連線 (${socket.remoteAddress})`);
            socket.destroy();
        }
    });

    socket.on('close', () => {
        devices.forEach((d, id) => {
            if (d.socket !== socket) return;   // 已經被新連線取代就不要刪
            devices.delete(id);
            log(`❌ 設備離線: ${id}`);
        });
    });
    socket.on('error', (e) => log(`⚠️ Socket 錯誤: ${e.message}`));
});

// 頭顯休眠或離開 Wi-Fi 時不會正常斷線，靠心跳判斷
setInterval(() => {
    const now = Date.now();
    devices.forEach((d) => {
        if (now - d.last_seen > HEARTBEAT_TIMEOUT_MS) d.socket.destroy();
    });
}, 5000).unref();

server.on('error', (err) => {
    log(`❌ 伺服器錯誤: ${err.message}`);
    process.exit(1);
});

server.listen(socketPort, socketIp, () => {
    log(`🖼️ 展覽房間 Socket Server 已啟動: ${roomName} (${roomId}) ${socketIp}:${socketPort}`);
    log(Object.keys(layout).length ? '📂 已載入保存的設定，設備連線後會自動套用' : '📂 尚無保存的設定');
});

['SIGTERM', 'SIGINT'].forEach((sig) => process.on(sig, () => process.exit(0)));
