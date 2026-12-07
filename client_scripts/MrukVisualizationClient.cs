using System;
using Meta.XR.MRUtilityKit;
using UnityEngine;

namespace MultiPlayer
{
    // Owns a dedicated diagnostic EffectMesh. Never toggles MRUK itself, authored room meshes,
    // scene colliders, passthrough, or meshes used by other effects/occlusion.
    [DisallowMultipleComponent]
    public sealed class MrukVisualizationClient : MonoBehaviour
    {
        public bool RequestedVisible { get; private set; }
        public bool Visible => RequestedVisible && Ready && effect != null && !effect.HideMesh && effect.isActiveAndEnabled;
        public bool Ready => effect != null && MRUK.Instance != null && MRUK.Instance.IsInitialized &&
                             room != null && effect.EffectMeshObjects.Count > 0;

        private CoPlayerSocketMgr socket;
        private EffectMesh effect;
        private MRUKRoom room;
        private int effectCreatedFrame;
        private float nextRefresh;
        private string requestId = "";
        private string lastError;
        private string lastReported;
        private bool reportPending;

        public void Initialize(CoPlayerSocketMgr manager)
        {
            socket = manager;
            RequestedVisible = false;
            socket.OnConnectionStatusChanged += OnConnection;
            Report(true);
        }

        public void HandleMessage(string json)
        {
            if (!MrukVisualizationProtocol.TryParse(json, socket.DeviceId, out var command, out string error)) return;
            if (error != null)
            {
                // Invalid/missing visible never changes the current state.
                SendState(command.request_id, error);
                return;
            }
            requestId = command.request_id;
            RequestedVisible = command.visible;
            lastError = null;
            Refresh();
            Report(true);
        }

        private void OnConnection(bool connected)
        {
            if (connected) Report(true);
        }

        private void Update()
        {
            if (Time.unscaledTime < nextRefresh) return;
            nextRefresh = Time.unscaledTime + 0.25f;
            Refresh();
            Report(reportPending);
        }

        private void Refresh()
        {
            try
            {
                if (!RequestedVisible)
                {
                    if (effect != null) effect.HideMesh = true;
                    return;
                }
                MRUK mruk = MRUK.Instance;
                if (mruk == null || !mruk.IsInitialized)
                {
                    if (effect != null) effect.HideMesh = true;
                    return;
                }
                MRUKRoom currentRoom = mruk.GetCurrentRoom();
                if (currentRoom == null)
                {
                    if (effect != null) effect.HideMesh = true;
                    return;
                }
                if (effect == null)
                {
                    var prefab = Resources.Load<GameObject>("MRUKDebugEffectMesh");
                    if (prefab == null) throw new InvalidOperationException("mruk_debug_prefab_missing");
                    var instance = Instantiate(prefab, mruk.transform);
                    effect = instance.GetComponent<EffectMesh>();
                    if (effect == null) { Destroy(instance); throw new InvalidOperationException("mruk_debug_effect_mesh_missing"); }
                    effect.HideMesh = true;
                    effect.SpawnOnStart = MRUK.RoomFilter.None;
                    effect.Labels &= ~MRUKAnchor.SceneLabels.GLOBAL_MESH;
                    effect.Colliders = false;
                    effect.CastShadow = false;
                    effectCreatedFrame = Time.frameCount;
                    return;
                }
                // EffectMesh.Start initializes its tracking settings; do not create geometry before it runs.
                if (Time.frameCount <= effectCreatedFrame) return;
                if (room != currentRoom || effect.EffectMeshObjects.Count == 0)
                {
                    effect.HideMesh = true;
                    effect.DestroyMesh();
                    effect.CreateMesh(currentRoom);
                    room = currentRoom;
                }
                effect.HideMesh = !RequestedVisible;
                lastError = effect.EffectMeshObjects.Count == 0 ? "mruk_room_has_no_meshes" : null;
            }
            catch (Exception ex)
            {
                // A failed creation must not leave partially created diagnostics visible.
                if (effect != null) effect.HideMesh = true;
                if (lastError != ex.Message) Debug.LogWarning($"[MRUK Visualization] {ex.Message}");
                lastError = ex.Message;
            }
        }

        private void Report(bool force)
        {
            string signature = $"{RequestedVisible}:{Visible}:{Ready}:{(effect != null ? effect.EffectMeshObjects.Count : 0)}:{lastError}:{requestId}";
            if (!force && signature == lastReported) return;
            if (socket == null || !socket.IsConnected) { reportPending = true; return; }
            reportPending = !SendState(requestId, lastError);
            if (!reportPending) lastReported = signature;
        }

        private bool SendState(string id, string error)
        {
            var payload = new MrukVisualizationStatePayload();
            var state = payload.mruk_visualization_state;
            state.device_id = socket.DeviceId;
            state.request_id = id ?? "";
            state.timestamp_ms = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
            state.requested_visible = RequestedVisible;
            state.visible = Visible;
            state.ready = Ready;
            state.mesh_count = effect != null ? effect.EffectMeshObjects.Count : 0;
            state.status = error != null ? "error" : (RequestedVisible && !Visible ? "pending" : "ok");
            state.error = error ?? "";
            return socket.TrySendData(JsonUtility.ToJson(payload));
        }

        private void OnDisable()
        {
            RequestedVisible = false;
            if (effect != null) effect.HideMesh = true;
            if (socket != null) socket.OnConnectionStatusChanged -= OnConnection;
        }

        private void OnDestroy()
        {
            if (effect == null) return;
            effect.HideMesh = true;
            effect.DestroyMesh();
            Destroy(effect.gameObject);
        }
    }
}
