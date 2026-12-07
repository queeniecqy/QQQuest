#!/usr/bin/env node
/**
 * Room TCP/IP Socket Server
 * 為每個房間啟動一個獨立的 TCP/IP Socket Server
 * Protocol updated to match Unity Client requirements.
 */

const net = require('net');
const path = require('path');
const fs = require('fs');
const { execFile } = require('child_process');

// 從命令行參數獲取配置
const args = process.argv.slice(2);
const roomId = args[0];
const roomName = args[1];
const socketIp = args[2] || '0.0.0.0';
const socketPort = parseInt(args[3]) || 3000;

const ADB_BIN = process.env.ADB || 'adb';
const AUTO_RESUME_REQUESTED = process.env.QQQUEST_AUTO_RESUME_ENABLED === '1';
// Manual-only mode: focus_state is logged, but ADB resume only runs from the UI button.
const AUTO_RESUME_ENABLED = false;
const AUTO_RESUME_PACKAGE = process.env.QQQUEST_AUTO_RESUME_PACKAGE || 'com.Awespire.OrientalBeauty';
const AUTO_RESUME_ACTIVITY = process.env.QQQUEST_AUTO_RESUME_ACTIVITY || 'com.unity3d.player.UnityPlayerGameActivity';
const AUTO_RESUME_ADB_PORT = process.env.QQQUEST_AUTO_RESUME_ADB_PORT || '5555';
const AUTO_RESUME_COOLDOWN_MS = parseInt(process.env.QQQUEST_AUTO_RESUME_COOLDOWN_MS || '5000', 10);
const AUTO_RESUME_COMMAND_TIMEOUT_MS = parseInt(process.env.QQQUEST_AUTO_RESUME_COMMAND_TIMEOUT_MS || '6000', 10);
const USER_POSITION_SYNC_CHAPTER = parseInt(process.env.QQQUEST_USER_POSITION_SYNC_CHAPTER || '5', 10);

if (!roomId || !roomName) {
    console.error('❌ 錯誤：缺少必要參數');
    console.error('用法: node room_socket_server.js <room_id> <room_name> [ip] [port]');
    process.exit(1);
}

// 日誌設置
const logDir = path.join(__dirname, '..', 'logs', 'socket_servers');
if (!fs.existsSync(logDir)) {
    fs.mkdirSync(logDir, { recursive: true });
}

const logFile = path.join(logDir, `room_${roomId}_${socketPort}.log`);

function log(message) {
    const timestamp = new Date().toISOString();
    const logMessage = `[${timestamp}] ${message}`;
    console.log(logMessage);
}

// --------------------------------------------------------------------------
// State Management
// --------------------------------------------------------------------------

// 保存所有連接的客戶端
const clients = new Map();
// 保存玩家信息: device_id -> { sequence, chapter, last_heartbeat_time, socket }
const players = new Map();
const autoResumeState = new Map();
// 使用者位置目標：全部設定（每軸可為 null = 不調整）＋ 個別設備設定（優先）
let desiredUserPosition = { x: null, y: null, z: null };
const deviceUserPositions = new Map();   // device_id -> { x, y, z }

// 序列號計數器
let sequenceCounter = 0;

// --------------------------------------------------------------------------
// Server Logic
// --------------------------------------------------------------------------

const server = net.createServer((socket) => {
    const clientAddress = `${socket.remoteAddress}:${socket.remotePort}`;
    log(`✅ 新客戶端連接: ${clientAddress} (房間: ${roomName})`);
    socket.setNoDelay(true);

    // 初始化客戶端基礎信息
    const clientInfo = {
        socket: socket,
        address: clientAddress,
        device_id: null,
        is_server: false,
        connected_at: new Date()
    };

    clients.set(socket, clientInfo);

    // 處理接收到的數據 (Socket Stream Parser)
    let buffer = '';

    socket.on('data', (data) => {
        buffer += data.toString();

        // 簡單的括號計數解析器 (Bracket Counting Parser)
        // 支持 NDJSON 和 Pretty Printed JSON
        let startIndex = 0;
        let braceCount = 0;
        let inString = false;
        let escaped = false;

        for (let i = 0; i < buffer.length; i++) {
            const char = buffer[i];

            if (!inString) {
                if (char === '{') {
                    if (braceCount === 0) {
                        startIndex = i;
                    }
                    braceCount++;
                } else if (char === '}') {
                    braceCount--;
                    if (braceCount === 0) {
                        // 找到一個完整的 JSON 對象
                        const jsonStr = buffer.substring(startIndex, i + 1);
                        try {
                            const message = JSON.parse(jsonStr);

                            // Log filtering for clean UI
                            if (message.message_type !== 'heartbeat') {
                                log(`📨 收到消息 (${clientInfo.device_id || clientAddress}): ${JSON.stringify(message)}`);
                            }
                            // else {
                            // log(`💓 Heartbeat from ${clientInfo.device_id}`);
                            // }

                            handleMessage(socket, message, clientInfo);

                        } catch (e) {
                            log(`⚠️ 解析消息失敗 (${clientAddress}): ${e.message}`);
                        }

                        // 移動緩衝區
                        buffer = buffer.substring(i + 1);
                        i = -1; // reset loop relative to new buffer
                        inString = false;
                        escaped = false;
                    }
                    else if (braceCount < 0) {
                        // 異常情況：多了右括號，可能是雜訊或不完整的流
                        // 重置
                        braceCount = 0;
                        buffer = buffer.substring(i + 1);
                        i = -1;
                    }
                } else if (char === '"') {
                    inString = true;
                }
            } else {
                // In String
                if (!escaped && char === '"') {
                    inString = false;
                } else if (!escaped && char === '\\') {
                    escaped = true;
                    continue; // Skip resetting escaped flag
                }
                escaped = false;
            }
        }

        // 防止緩衝區過大 (例如異常數據導致永遠不閉合)
        if (buffer.length > 1024 * 1024) { // 1MB Limit
            log(`⚠️ 緩衝區溢出，清空數據 (${clientAddress})`);
            buffer = '';
        }
    });

    socket.on('close', () => {
        log(`❌ 客戶端斷開連接: ${clientInfo.device_id || clientAddress}`);

        // 移除玩家記錄
        if (clientInfo.device_id && players.has(clientInfo.device_id)) {
            // 注意：我們可能想保留 sequence 一段時間以便重連？
            // 根據需求，這裡暫時完全移除，或者保留在 players map 但 socket 為 null
            players.delete(clientInfo.device_id);
            log(`🗑️ 移除玩家記錄: ${clientInfo.device_id}`);
        }

        clients.delete(socket);
    });

    socket.on('error', (err) => {
        log(`❌ Socket 錯誤 (${clientAddress}): ${err.message}`);
    });
});

/**
 * 處理消息分發
 */
function handleMessage(socket, message, clientInfo) {
    // 優先檢查 standard Unity format: { "message_type": "..." }
    // 老協議使用 { "type": "..." }

    const msgType = message.message_type || message.type;

    switch (msgType) {
        // -------------------------
        // Core Unity Protocol
        // -------------------------

        case 'heartbeat':
            handleHeartbeat(socket, message, clientInfo);
            break;

        case 'identify':
            handleIdentify(socket, message, clientInfo);
            break;

        case 'ready_to_move':
            handleReadyToMove(socket, message, clientInfo);
            break;

        case 'focus_state':
            handleFocusState(socket, message, clientInfo);
            break;

        case 'user_transform_sync':
            handleUserTransformSync(socket, message, clientInfo);
            break;

        case 'mruk_visualization_state':
            handleMrukVisualizationState(socket, message, clientInfo);
            break;

        // -------------------------
        // Legacy / Admin Protocol
        // -------------------------

        case 'login': // Admin or Debug client login
            handleLogin(socket, message, clientInfo);
            break;

        case 'admin_broadcast': // Python UI Command
            handleAdminBroadcast(socket, message, clientInfo);
            break;

        case 'reset_sequences': // Python UI Command
            handleResetSequences(socket, message, clientInfo);
            break;

        case 'admin_unicast': // Python UI Command
            handleAdminUnicast(socket, message, clientInfo);
            break;

        case 'set_user_position_target':
            handleSetUserPositionTarget(socket, message, clientInfo);
            break;

        case 'set_mruk_visualization': // Python UI Command
            handleSetMrukVisualization(socket, message, clientInfo);
            break;

        case 'who':
            handleWho(socket, message, clientInfo);
            break;

        default:
            // 轉發未知消息？或者忽略
            log(`⚠️ 未知消息類型: ${msgType}`);
    }
}

// --------------------------------------------------------------------------
// Handlers
// --------------------------------------------------------------------------


/**
 * 處理心跳
 * 更新玩家狀態並回復 PositionInfo (Update)
 */
function handleHeartbeat(socket, message, clientInfo) {
    // Payload structure: { message_type: 'heartbeat', heartbeat: { device_id: '...', chapter: number, ... } }
    const hb = message.heartbeat;
    if (!hb || !hb.device_id) return;

    const deviceId = hb.device_id;
    clientInfo.device_id = deviceId; // Ensure bind

    // Update Player State
    let player = players.get(deviceId);
    if (!player) {
        // 新玩家 (或者 identify 沒調用直接發 heartbeat)
        player = createPlayer(deviceId, socket);
    }

    // Update data
    player.socket = socket; // 更新 socket 引用 (重連情況)
    player.last_heartbeat_time = Date.now();
    player.chapter = normalizeChapter(hb.chapter, player.chapter);
    player.message = hb.message;      // Store custom message (e.g. time string)
    player.timestamp = hb.timestamp;  // Store timestamp
    player.address = normalizeRemoteAddress(socket.remoteAddress);

    // 頭顯位置／朝向（供後台「房間設備地圖」使用）。
    // Unity 心跳 UpdateData() 帶的是 SpaceCalibrationMapper 座標；欄位名沿用 vrcontrol 協定
    // （head_position / head_forward），同時容忍幾種常見寫法，避免版本差異就整個拿不到。
    const headPos = normalizeVector3(hb.head_position || hb.headPosition || hb.head_pos || hb.hmd_position);
    if (headPos) {
        player.head_position = headPos;
        player.head_forward = normalizeVector3(hb.head_forward || hb.headForward || hb.hmd_forward);
        player.position_updated_at = Date.now();
    }

    // 頭盔離地高度（HeadsetHeightData）與 MRUK 藍空間狀態；舊版 App 沒有這些欄位就維持原值
    const headsetHeight = normalizeHeadsetHeight(hb.headset_height);
    if (headsetHeight) {
        player.headset_height = headsetHeight;
        player.headset_height_updated_at = Date.now();
    }
    if (typeof hb.mruk_visualization_requested === 'boolean') {
        player.mruk_visualization = Object.assign(player.mruk_visualization || {}, {
            requested_visible: hb.mruk_visualization_requested,
            visible: hb.mruk_visualization_visible === true,
            ready: hb.mruk_visualization_ready === true,
            updated_at: Date.now()
        });
    }

    // Respond with PositionInfo (Update)
    // Unity expects: PositionInfo { player_count, ... }
    // Unity MsgType: "update"
    const response = {
        message_type: "update",
        player_count: players.size,
        timestamp: Date.now()
    };

    sendJson(socket, response);
    maybeApplySavedUserPositionTarget(player, `heartbeat_chapter_${player.chapter}`);
}

// ... existing code ...

/**
 * 處理 Who 指令 (Admin/Debug)
 * 返回當前所有連線玩家信息
 */
function handleWho(socket, message, clientInfo) {
    const playerList = [];
    players.forEach((p, deviceId) => {
        playerList.push({
            device_id: deviceId,
            chapter: p.chapter,
            language: (p.language === undefined ? -1 : p.language),
            sequence: p.sequence,
            message: p.message,
            timestamp: p.timestamp,
            last_heartbeat: p.last_heartbeat_time,
            address: normalizeRemoteAddress(p.socket ? p.socket.remoteAddress : p.address),
            focus_state: p.focus_state || null,
            last_focus_time: p.last_focus_time || null,
            last_adb_resume: p.last_adb_resume || null,
            user_position_z: p.user_transform && p.user_transform.position ? p.user_transform.position.z : null,
            user_position: p.user_transform && p.user_transform.position ? p.user_transform.position : null,
            user_position_target: resolveUserPositionTarget(p),
            head_position: p.head_position || null,
            head_forward: p.head_forward || null,
            position_updated_at: p.position_updated_at || null,
            headset_height: p.headset_height || null,
            headset_height_updated_at: p.headset_height_updated_at || null,
            mruk_visualization: p.mruk_visualization || null
        });
    });

    const response = {
        message_type: "who_response",
        players_count: players.size,
        players: playerList
    };

    sendJson(socket, response);
}


/**
 * 處理 Identify
 * 分配 Sequence ID
 */
function handleIdentify(socket, message, clientInfo) {
    // Payload: { message_type: 'identify', device_id: '...' }
    const deviceId = message.device_id;
    if (!deviceId) return;

    clientInfo.device_id = deviceId;

    let player = players.get(deviceId);
    if (!player) {
        player = createPlayer(deviceId, socket);
    } else {
        // 已經存在，可能重連，socket 更新
        player.socket = socket;
    }

    log(`🆔 Identify: ${deviceId} -> Seq: ${player.sequence}`);

    // Send AssignSequencePayload
    // Unity MsgType: "assign_sequence"
    const response = {
        message_type: "assign_sequence",
        sequence: player.sequence,
        device_id: deviceId
    };

    sendJson(socket, response);
}

/**
 * 處理 ReadyToMove
 */
function handleReadyToMove(socket, message, clientInfo) {
    // Payload: { message_type: 'ready_to_move', ready_to_move: { device_id: '...', chapter: 1/-1 } }
    const rtm = message.ready_to_move;
    if (rtm && rtm.device_id) {
        // Optional: track readiness in player state
        // log(`Ready State ${rtm.device_id}: ${rtm.chapter}`);
    }
}

/**
 * 處理 Unity focus / pause 狀態。
 * Unity 發現 Quest 誤觸系統層時，server 直接用 ADB 嘗試把遊戲帶回前景。
 */
function handleFocusState(socket, message, clientInfo) {
    const focus = message.focus_state || message.data || {};
    const deviceId = focus.device_id || message.device_id || clientInfo.device_id;

    if (!deviceId) {
        log(`⚠️ focus_state 缺少 device_id (${clientInfo.address})`);
        return;
    }

    clientInfo.device_id = deviceId;

    let player = players.get(deviceId);
    if (!player) {
        player = createPlayer(deviceId, socket);
    }

    player.socket = socket;
    player.address = normalizeRemoteAddress(socket.remoteAddress);
    player.focus_state = focus;
    player.last_focus_time = Date.now();
    if (focus.chapter !== undefined && focus.chapter !== null) {
        player.chapter = normalizeChapter(focus.chapter, player.chapter);
    }

    const eventName = String(focus.event_name || '').toLowerCase();
    const hasInputFocus = focus.has_input_focus;
    const appPaused = focus.app_paused === true;
    const shouldResume = AUTO_RESUME_ENABLED && (
        appPaused ||
        hasInputFocus === false ||
        eventName.includes('lost') ||
        eventName.includes('pause')
    );

    log(
        `🥽 FocusState ${deviceId}: event=${focus.event_name || 'unknown'} ` +
        `input=${hasInputFocus} paused=${appPaused} reason=${focus.reason || ''}`
    );

    if (shouldResume) {
        triggerAutoResume(deviceId, player, focus);
    }
}

/**
 * 處理 Client 回傳的使用者 transform，同步到房間管理 UI。
 */
function handleUserTransformSync(socket, message, clientInfo) {
    const payload = message.user_transform_sync || message.data || {};
    const deviceId = payload.device_id || message.device_id || clientInfo.device_id;

    if (!deviceId) {
        log(`⚠️ user_transform_sync 缺少 device_id (${clientInfo.address})`);
        return;
    }

    clientInfo.device_id = deviceId;

    let player = players.get(deviceId);
    if (!player) {
        player = createPlayer(deviceId, socket);
    }

    player.socket = socket;
    player.address = normalizeRemoteAddress(socket.remoteAddress);

    const chapter = normalizeChapter(payload.chapter, player.chapter);
    player.chapter = chapter;
    player.user_transform = {
        position: normalizeVector3(payload.position),
        rotation: normalizeVector3(payload.rotation),
        scale: normalizeVector3(payload.scale),
        reason: String(payload.reason || ''),
        timestamp: normalizeNumber(payload.timestamp, Date.now()),
        sequence: normalizeInteger(payload.sequence, player.sequence),
        chapter,
        updated_at: Date.now()
    };

    const positionZ = player.user_transform.position ? player.user_transform.position.z : null;
    const zText = positionZ === null ? 'n/a' : positionZ.toFixed(3);
    log(`📍 UserTransform ${deviceId}: z=${zText} reason=${player.user_transform.reason || 'sync'}`);
    maybeApplySavedUserPositionTarget(player, 'user_transform_sync');
}

/**
 * 處理 Admin Broadcast
 * 這是 Python UI 用來發送 MoveCommand 或其他指令給所有 Unity Client 的接口
 */
function handleAdminBroadcast(socket, message, clientInfo) {
    // Payload: { type: 'admin_broadcast', data: { message_type: 'move_command', ... } }

    const broadcastPayload = message.data;
    if (!broadcastPayload) return;

    log(`📢 Admin Broadcast from ${clientInfo.device_id || clientInfo.address}`);

    // Broadcast to ALL connected sockets
    broadcast(broadcastPayload);

    // 記錄語言（讓後台面板顯示每台目前語言）
    if (broadcastPayload.message_type === 'set_language') {
        const gi = broadcastPayload.group_index === 1 ? 1 : 0;
        players.forEach((p) => { p.language = gi; });
    }

    sendJson(socket, {
        type: 'command_response',
        success: true,
        message: 'Broadcast sent'
    });
}

/**
 * 處理 Admin Unicast
 * 發送指令給特定設備
 */
function handleAdminUnicast(socket, message, clientInfo) {
    // Payload: { type: 'admin_unicast', target_device_id: '...', data: { ... } }
    // Note: Python SocketClient wraps everything in 'data', so we might receive:
    // { type: 'admin_unicast', data: { target_device_id: '...', data: { ... } } }

    let targetId = message.target_device_id;
    let unicastPayload = message.data;

    // Check if data is wrapped inside message.data (as sent by Python SocketClient)
    if (!targetId && message.data && message.data.target_device_id) {
        targetId = message.data.target_device_id;
        unicastPayload = message.data.data;
    }

    if (!targetId || !unicastPayload) {
        sendJson(socket, {
            type: 'command_response',
            success: false,
            message: 'Missing target_device_id or data'
        });
        return;
    }

    log(`🎯 Admin Unicast to ${targetId} from ${clientInfo.device_id || clientInfo.address}`);

    const targetPlayer = players.get(targetId);
    if (targetPlayer && targetPlayer.socket) {
        sendJson(targetPlayer.socket, unicastPayload);
        // 記錄語言（讓後台面板顯示每台目前語言）
        if (unicastPayload && unicastPayload.message_type === 'set_language') {
            targetPlayer.language = unicastPayload.group_index === 1 ? 1 : 0;
        }
        sendJson(socket, {
            type: 'command_response',
            success: true,
            message: `Unicast sent to ${targetId}`
        });
    } else {
        sendJson(socket, {
            type: 'command_response',
            success: false,
            message: `Target device ${targetId} not found or not connected`
        });
    }
}

/**
 * 更新房間記憶的使用者位置 z 值，必要時立即套用到目前連線中的設備。
 */
function handleSetUserPositionTarget(socket, message, clientInfo) {
    // payload: { x?, y?, z?, device_id?, clear?, apply_now?, force? }
    //   沒有 device_id → 設定「全部」；有 device_id → 設定該台（clear: true = 移除該台設定，回到全部設定）
    //   x / y / z 缺少或 null = 該軸不調整（舊版只送 z 也照常運作）
    //   force: true = 不管目前章節，立即送給連線中的設備（後台按「套用」）
    const payload = message.data || {};
    const deviceId = payload.device_id ? String(payload.device_id) : null;
    const axes = normalizeAxisTarget(payload);
    const applyNow = payload.apply_now !== false;
    const force = payload.force === true;

    if (deviceId) {
        if (payload.clear || !axes) {
            deviceUserPositions.delete(deviceId);
        } else {
            deviceUserPositions.set(deviceId, axes);
        }
    } else {
        desiredUserPosition = axes || { x: null, y: null, z: null };
    }

    let appliedCount = 0;
    if (applyNow) {
        if (deviceId) {
            const player = players.get(deviceId);
            if (player && maybeApplySavedUserPositionTarget(player, 'admin_set_device_target', force)) appliedCount = 1;
        } else {
            appliedCount = applySavedUserPositionTargetToEligiblePlayers('admin_set_target', force);
        }
    }

    const scope = deviceId ? `device ${deviceId}${payload.clear ? ' (cleared)' : ''}` : 'all';
    log(`💾 User position target [${scope}] = ${formatAxes(deviceId ? deviceUserPositions.get(deviceId) : desiredUserPosition)} applied=${appliedCount}${force ? ' (force)' : ''}`);

    sendJson(socket, {
        type: 'command_response',
        success: true,
        message: `User position target updated (${scope})`,
        applied_count: appliedCount,
        target: deviceId ? (deviceUserPositions.get(deviceId) || null) : desiredUserPosition
    });
}

/**
 * 處理 App 回報的 MRUK 藍空間狀態（切換結果、網格數、錯誤）。
 */
function handleMrukVisualizationState(socket, message, clientInfo) {
    const st = message.mruk_visualization_state || {};
    const deviceId = st.device_id || clientInfo.device_id;
    if (!deviceId) return;

    clientInfo.device_id = deviceId;
    let player = players.get(deviceId);
    if (!player) {
        player = createPlayer(deviceId, socket);
    }
    player.socket = socket;

    player.mruk_visualization = Object.assign(player.mruk_visualization || {}, {
        requested_visible: st.requested_visible === true,
        visible: st.visible === true,
        ready: st.ready === true,
        mesh_count: normalizeInteger(st.mesh_count, 0),
        status: String(st.status || '').slice(0, 32),
        error: String(st.error || '').slice(0, 200),
        request_id: String(st.request_id || '').slice(0, 128),
        updated_at: Date.now()
    });
    const v = player.mruk_visualization;
    log(`🧊 MRUK 藍空間 ${deviceId}: requested=${v.requested_visible} visible=${v.visible} ready=${v.ready} meshes=${v.mesh_count} status=${v.status}${v.error ? ' error=' + v.error : ''}`);
}

/**
 * 後台切換 MRUK 藍空間顯示。
 * payload: { visible: true/false, device_ids?: [...] }（沒給 device_ids = 全部連線中的設備）
 */
function handleSetMrukVisualization(socket, message, clientInfo) {
    const payload = message.data || {};
    if (typeof payload.visible !== 'boolean') {
        sendJson(socket, { type: 'command_response', success: false, message: 'visible must be boolean' });
        return;
    }

    const requested = Array.isArray(payload.device_ids) ? payload.device_ids.map(String) : null;
    const targets = requested || Array.from(players.keys());
    const sent = [];
    const missing = [];
    const requestId = `admin-${Date.now()}`;

    targets.forEach((deviceId) => {
        const player = players.get(deviceId);
        if (!player || !player.socket || !player.socket.writable) {
            missing.push(deviceId);
            return;
        }
        sendJson(player.socket, {
            message_type: 'mruk_visualization',
            mruk_visualization: { device_id: deviceId, request_id: requestId, visible: payload.visible }
        });
        sent.push(deviceId);
    });

    log(`🧊 Set MRUK 藍空間 visible=${payload.visible} → sent [${sent.join(', ')}]${missing.length ? ' missing [' + missing.join(', ') + ']' : ''}`);
    sendJson(socket, {
        type: 'command_response',
        success: sent.length > 0,
        message: sent.length ? `Sent to ${sent.length} device(s)` : 'No connected target device',
        sent,
        missing,
        request_id: requestId
    });
}

/**
 * 處理 Reset Sequences
 */
function handleResetSequences(socket, message, clientInfo) {
    log(`🔄 Resetting Sequences (Requested by ${clientInfo.device_id || clientInfo.address})`);

    sequenceCounter = 0;
    players.clear();

    sendJson(socket, {
        type: 'command_response',
        success: true,
        message: 'Sequences reset and player list cleared.'
    });
}

/**
 * 處理 Login (Legacy / Admin)
 */
function handleLogin(socket, message, clientInfo) {
    const deviceId = message.device_id;
    if (deviceId) {
        clientInfo.device_id = deviceId;
        clientInfo.is_server = (deviceId === 'Server');

        sendJson(socket, {
            type: 'login_response',
            success: true,
            message: `Logged in as ${deviceId}`
        });
    }
}



// --------------------------------------------------------------------------
// Helpers
// --------------------------------------------------------------------------

function createPlayer(deviceId, socket) {
    sequenceCounter++;
    const player = {
        device_id: deviceId,
        sequence: sequenceCounter,
        chapter: -1,
        // 新連上（含 restart 後重連）的設備，app 剛啟動會套用預設 group 0 → 中文。
        // 所以預設 0；之後被 set_language 指令改成 1(英文)。restart→斷線刪除→重連建新 player→自動回 0(中文)。
        language: 0,
        last_heartbeat_time: Date.now(),
        socket: socket,
        address: normalizeRemoteAddress(socket.remoteAddress),
        user_transform: null
    };
    players.set(deviceId, player);
    return player;
}

function normalizeNumber(value, fallback = null) {
    if (typeof value === 'number' && Number.isFinite(value)) {
        return value;
    }

    const parsed = Number(value);
    if (Number.isFinite(parsed)) {
        return parsed;
    }

    return fallback;
}

function normalizeInteger(value, fallback = null) {
    const parsed = normalizeNumber(value, null);
    if (parsed === null) {
        return fallback;
    }

    return Math.trunc(parsed);
}

desiredUserPosition = {
    x: normalizeNumber(process.env.QQQUEST_USER_POSITION_X, null),
    y: normalizeNumber(process.env.QQQUEST_USER_POSITION_Y, null),
    z: normalizeNumber(process.env.QQQUEST_USER_POSITION_Z, null)
};
try {
    const savedDevices = JSON.parse(process.env.QQQUEST_USER_POSITION_DEVICES || '{}');
    Object.entries(savedDevices).forEach(([deviceId, axes]) => {
        const t = normalizeAxisTarget(axes);
        if (t) deviceUserPositions.set(deviceId, t);
    });
} catch (e) {
    console.log(`⚠️ QQQUEST_USER_POSITION_DEVICES 解析失敗: ${e.message}`);
}

function normalizeChapter(value, fallback = -1) {
    return normalizeInteger(value, fallback);
}

function normalizeHeadsetHeight(value) {
    // HeadsetHeightData：數值欄位 → number 或 null，布林欄位 → boolean
    if (!value || typeof value !== 'object') return null;
    const num = v => normalizeNumber(v, null);
    return {
        timestamp_ms: num(value.timestamp_ms),
        tracking_valid: value.tracking_valid === true,
        tracking_origin: String(value.tracking_origin || 'unknown').slice(0, 32),
        located: value.located === true,
        head_height_tracking_valid: value.head_height_tracking_valid === true,
        head_height_tracking_m: num(value.head_height_tracking_m),
        head_height_mruk_valid: value.head_height_mruk_valid === true,
        head_height_mruk_m: num(value.head_height_mruk_m),
        floor_offset_tracking_m: num(value.floor_offset_tracking_m)
    };
}

function normalizeVector3(value) {
    if (!value || typeof value !== 'object') {
        return null;
    }

    const x = normalizeNumber(value.x, null);
    const y = normalizeNumber(value.y, null);
    const z = normalizeNumber(value.z, null);

    if (x === null && y === null && z === null) {
        return null;
    }

    return {
        x: x === null ? 0 : x,
        y: y === null ? 0 : y,
        z: z === null ? 0 : z
    };
}

function normalizeAxisTarget(src) {
    // { x, y, z } → 每軸 number 或 null；三軸都沒有則回傳 null
    if (!src || typeof src !== 'object') return null;
    // 注意：Number(null) === 0，所以 null / undefined / 空字串必須先擋掉，
    // 否則「不調整」的軸會被當成 0 而把使用者位置歸零
    const axis = v => (v === null || v === undefined || v === '') ? null : normalizeNumber(v, null);
    const t = { x: axis(src.x), y: axis(src.y), z: axis(src.z) };
    return (t.x === null && t.y === null && t.z === null) ? null : t;
}

function formatAxes(t) {
    if (!t) return '(none)';
    return ['x', 'y', 'z'].map(a => `${a}=${t[a] === null || t[a] === undefined ? '-' : Number(t[a]).toFixed(3)}`).join(' ');
}

function resolveUserPositionTarget(player) {
    // 個別設定的軸優先，沒設的軸用全部設定
    const own = deviceUserPositions.get(player.device_id) || {};
    const pick = a => (own[a] !== null && own[a] !== undefined) ? own[a] : desiredUserPosition[a];
    const t = { x: pick('x'), y: pick('y'), z: pick('z') };
    return (t.x === null && t.y === null && t.z === null) ? null : t;
}

function buildUserPositionAdjustPayload(player, target, reason) {
    // has_x / has_y / has_z 告訴 App 哪些軸要改；沒指定的軸不動。
    // z 一律帶值：沒指定 z 時帶「目前的 z」，讓尚未更新的舊版 App（只認 z）不會被歸零。
    const current = player.user_transform && player.user_transform.position ? player.user_transform.position : null;
    const zValue = target.z !== null ? target.z : (current ? normalizeNumber(current.z, 0) : 0);
    return {
        message_type: 'user_position_adjust',
        user_position_adjust: {
            device_id: player.device_id,
            x: target.x !== null ? target.x : 0,
            y: target.y !== null ? target.y : 0,
            z: zValue,
            has_x: target.x !== null,
            has_y: target.y !== null,
            has_z: target.z !== null,
            reason: reason || '',
            timestamp: Date.now()
        }
    };
}

// force = true：後台手動套用，略過章節限制、「已在目標位置」與冷卻檢查，一定送出
function maybeApplySavedUserPositionTarget(player, reason = 'saved_target', force = false) {
    if (!player || !player.socket || !player.socket.writable) {
        return false;
    }

    const target = resolveUserPositionTarget(player);
    if (!target) {
        return false;
    }

    const currentChapter = normalizeChapter(player.chapter, -1);
    const canAutoApply = currentChapter === 0 || currentChapter === USER_POSITION_SYNC_CHAPTER;
    if (!force && !canAutoApply) {
        return false;
    }

    // x/y/z 在 Unity 端是物件偏移（初始位置 + 值，重送無害），玩家位置不會跟著變，
    // 所以不能用回報的玩家位置判斷「已套用」；改成同一組值在同一個章節（0 或 5）只自動送一次。
    // 重連會建新的 player，自然會再送一次。force（後台按「套用」）一律送。
    const key = formatAxes(target);
    if (!force && player.last_user_position_command_key === key &&
        player.last_user_position_command_chapter === currentChapter) {
        return false;
    }

    sendJson(player.socket, buildUserPositionAdjustPayload(player, target, reason));
    player.last_user_position_command_key = key;
    player.last_user_position_command_chapter = currentChapter;
    player.last_user_position_command_at = Date.now();
    log(`📐 Apply user position ${player.device_id}: ${key} chapter=${currentChapter} reason=${reason}${force ? ' (force)' : ''}`);
    return true;
}

function applySavedUserPositionTargetToEligiblePlayers(reason = 'saved_target', force = false) {
    let appliedCount = 0;
    players.forEach((player) => {
        if (maybeApplySavedUserPositionTarget(player, reason, force)) {
            appliedCount += 1;
        }
    });
    return appliedCount;
}

function normalizeRemoteAddress(remoteAddress) {
    if (!remoteAddress) return '';

    if (remoteAddress.startsWith('::ffff:')) {
        return remoteAddress.substring('::ffff:'.length);
    }

    if (remoteAddress === '::1') {
        return '127.0.0.1';
    }

    return remoteAddress;
}

function getAdbTargetForPlayer(player) {
    const ip = normalizeRemoteAddress(player && player.socket ? player.socket.remoteAddress : player.address);
    if (!ip) return '';

    if (ip.includes(':') && !ip.includes('.')) {
        return ip;
    }

    return `${ip}:${AUTO_RESUME_ADB_PORT}`;
}

function triggerAutoResume(deviceId, player, focus) {
    const now = Date.now();
    const state = autoResumeState.get(deviceId) || { last_trigger_at: 0, in_flight: false };

    if (state.in_flight) {
        log(`⏳ Auto resume 已在執行中，略過重複觸發: ${deviceId}`);
        return;
    }

    if (now - state.last_trigger_at < AUTO_RESUME_COOLDOWN_MS) {
        log(`⏱️ Auto resume cooldown 中，略過: ${deviceId}`);
        return;
    }

    state.last_trigger_at = now;
    state.in_flight = true;
    autoResumeState.set(deviceId, state);

    runAutoResumeSequence(deviceId, player, focus)
        .catch((err) => {
            log(`❌ Auto resume 例外 ${deviceId}: ${err.message}`);
        })
        .finally(() => {
            state.in_flight = false;
            autoResumeState.set(deviceId, state);
        });
}

async function runAutoResumeSequence(deviceId, player, focus) {
    const target = getAdbTargetForPlayer(player);
    if (!target) {
        log(`⚠️ Auto resume 找不到 ADB target: ${deviceId}`);
        return;
    }

    log(`🎮 Auto resume ${deviceId} via ${target} (${focus.event_name || 'focus_state'})`);

    const connectResult = await runAdb(['connect', target], 'adb connect');
    if (!connectResult.success && !connectResult.output.includes('already connected')) {
        log(`⚠️ ADB connect 可能失敗 ${deviceId}: ${connectResult.output}`);
    }

    await runAdbShell(target, ['input', 'keyevent', 'KEYCODE_ESCAPE'], 'escape');
    await sleep(150);
    await runAdbShell(target, ['input', 'keyevent', '4'], 'back 1');
    await sleep(150);
    await runAdbShell(target, ['input', 'keyevent', '4'], 'back 2');
    await sleep(150);

    const component = `${AUTO_RESUME_PACKAGE}/${AUTO_RESUME_ACTIVITY}`;
    await runAdbShell(target, [
        'am', 'start',
        '--activity-reorder-to-front',
        '--activity-single-top',
        '--activity-no-animation',
        '-a', 'android.intent.action.MAIN',
        '-c', 'android.intent.category.LAUNCHER',
        '-c', 'com.oculus.intent.category.VR',
        '-n', component
    ], 'explicit vr activity');
    await sleep(250);

    await runAdbShell(target, [
        'monkey',
        '-p', AUTO_RESUME_PACKAGE,
        '-c', 'android.intent.category.LAUNCHER',
        '1'
    ], 'monkey');
    await sleep(250);

    const finalStart = await runAdbShell(target, [
        'am', 'start',
        '--activity-reorder-to-front',
        '--activity-single-top',
        '--activity-no-animation',
        '-a', 'android.intent.action.MAIN',
        '-c', 'android.intent.category.LAUNCHER',
        '-c', 'com.oculus.intent.category.VR',
        '-n', component
    ], 'final explicit vr activity');

    const focusCheck = await runAdbShell(target, [
        'dumpsys', 'window', 'windows'
    ], 'focus check', 8000, false);

    const focusOk = focusCheck.output.includes(AUTO_RESUME_PACKAGE);
    player.last_adb_resume = {
        at: Date.now(),
        target,
        success: finalStart.success,
        focus_ok: focusOk,
        event_name: focus.event_name || ''
    };

    log(`✅ Auto resume 已送出 ${deviceId}: command=${finalStart.success} focus_has_app=${focusOk}`);
}

function runAdb(args, label, timeoutMs = AUTO_RESUME_COMMAND_TIMEOUT_MS, shouldLog = true) {
    return new Promise((resolve) => {
        execFile(ADB_BIN, args, { timeout: timeoutMs }, (err, stdout, stderr) => {
            const output = [stdout, stderr, err ? err.message : '']
                .filter(Boolean)
                .join('\n')
                .trim();
            const success = !err;

            if (shouldLog) {
                if (success) {
                    log(`ADB ${label}: ${output || 'OK'}`);
                } else {
                    log(`⚠️ ADB ${label} failed: ${output}`);
                }
            }

            resolve({ success, output });
        });
    });
}

function runAdbShell(target, shellArgs, label, timeoutMs = AUTO_RESUME_COMMAND_TIMEOUT_MS, shouldLog = true) {
    return runAdb(['-s', target, 'shell', ...shellArgs], label, timeoutMs, shouldLog);
}

function sleep(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
}

function sendJson(socket, data) {
    if (socket && socket.writable) {
        socket.write(JSON.stringify(data) + '\n');
    }
}

function broadcast(data, excludeSocket = null) {
    let count = 0;
    const jsonStr = JSON.stringify(data) + '\n';

    for (const socket of clients.keys()) {
        if (socket !== excludeSocket && socket.writable) {
            try {
                socket.write(jsonStr);
                count++;
            } catch (e) {
                log(`Failed to broadcast to socket: ${e.message}`);
            }
        }
    }
    log(`📢 Broadcasted to ${count} clients: ${JSON.stringify(data)}`);
}

// --------------------------------------------------------------------------
// Server Startup
// --------------------------------------------------------------------------

server.on('error', (err) => {
    log(`❌ 服務器錯誤: ${err.message}`);
    if (err.code === 'EADDRINUSE') {
        process.exit(1);
    }
});

server.listen(socketPort, socketIp, () => {
    log(`🚀 Socket Server 已啟動`);
    log(`📡 監聽地址: ${socketIp}:${socketPort}`);
    log(`🏠 房間: ${roomName} (ID: ${roomId})`);
    log(`🎮 Resume mode: manual resume only${AUTO_RESUME_REQUESTED ? ' (QQQUEST_AUTO_RESUME_ENABLED ignored)' : ''}`);
    log(`📐 Saved user position target: ${formatAxes(desiredUserPosition)}; per-device: ${deviceUserPositions.size}`);

    // Stdout for Python manager
    process.stdout.write(JSON.stringify({
        status: 'started',
        room_id: roomId,
        room_name: roomName,
        ip: socketIp,
        port: socketPort
    }) + '\n');
});

process.on('SIGTERM', () => {
    log('🛑 SIGTERM received, shutting down...');
    server.close(() => process.exit(0));
});

process.on('SIGINT', () => {
    log('🛑 SIGINT received, shutting down...');
    server.close(() => process.exit(0));
});
