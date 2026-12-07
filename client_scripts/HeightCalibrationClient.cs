using UnityEngine;
using System;
using System.Text;
using System.Collections.Generic;

// Reuse your existing namespace or use a new one
namespace MultiPlayer
{
    // Make sure this class is attached to a GameObject in your scene
    public class HeightCalibrationClient : MonoBehaviour
    {
        [Header("Target Objects")]
        public List<GameObject> chenyuhui = new List<GameObject>();
        // 3in1 starts with digit, so we use a valid C# identifier
        public List<GameObject> obj3in1 = new List<GameObject>();
        public List<GameObject> hollow = new List<GameObject>();

        [Header("Calibration Settings")]
        [Tooltip("Scale factor for height. If server sends 100 and you want 1.0m, set to 0.01.")]
        public float heightScale = 0.01f;

        [Tooltip("Apply the server's user_position_adjust x / y / z as an offset (added to the initial local position) to every object in the lists.")]
        public bool applyUserPositionOffset = true;

        // Initial local positions; every offset is applied relative to these
        private readonly Dictionary<Transform, Vector3> initialLocalPositions = new Dictionary<Transform, Vector3>();

        // Current offsets (latest values from the server, not accumulated)
        private Vector3 positionOffset = Vector3.zero;
        private int heightChen;
        private int height3in1;
        private int heightHollow;

        // Reference to the Socket Manager
        private CoPlayerSocketMgr socketMgr;

        void Start()
        {
            // Record initial positions
            RecordInitialPositions(chenyuhui);
            RecordInitialPositions(obj3in1);
            RecordInitialPositions(hollow);

            socketMgr = CoPlayerSocketMgr.Instance;
            if (socketMgr == null)
            {
                Debug.LogError("[HeightCalibrationClient] CoPlayerSocketMgr instance not found!");
                return;
            }

            // Subscribe to message events
            socketMgr.OnMessageReceived += OnMessageReceived;
            Debug.Log("[HeightCalibrationClient] Listening for commands...");
        }

        void OnDestroy()
        {
            if (socketMgr != null)
            {
                socketMgr.OnMessageReceived -= OnMessageReceived;
            }
        }

        private void OnMessageReceived(string jsonMessage)
        {
            try
            {
                if (applyUserPositionOffset && jsonMessage.Contains("\"user_position_adjust\""))
                {
                    HandleUserPositionAdjust(jsonMessage);
                    return;
                }

                // We do a simple check for "message_type":"height_calibration"
                // This avoids full parsing if it's not our message
                if (jsonMessage.Contains("\"height_calibration\""))
                {
                    // Basic parsing
                    // Since "3in1_height" is invalid for JsonUtility optimization,
                    // and we might not have NewtonSoft, we can do manual extraction
                    // or a simple wrapper.

                    // Let's use a helper that parses standard keys,
                    // and manually extract 3in1 if needed.

                    HeightCalibPayload payload = JsonUtility.FromJson<HeightCalibPayload>(jsonMessage);

                    if (payload != null && payload.message_type == "height_calibration")
                    {
                         // Check target device id if present (handled by server unicast usually,
                         // but if it's broadcast, we can check again)
                         // For now, we assume if we received it, we process it.

                         // Parse 3in1 manually because JsonUtility won't map "3in1_height" to a field easily
                         // unless we use a standardized naming.
                         // Hacky extract for "3in1_height"
                         int val3in1 = ExtractInt(jsonMessage, "3in1_height");

                         ApplyHeights(payload.chenyuhui_height, val3in1, payload.hollow_height);
                    }
                }
            }
            catch (Exception e)
            {
                Debug.LogError($"[HeightCalibrationClient] Error parsing: {e.Message}");
            }
        }

        // user_position_adjust: x / y / z are offsets. Axes without has_x / has_y / has_z keep their previous offset.
        // Offsets replace the previous ones (initial + value), so the server re-sending the same value is harmless.
        private void HandleUserPositionAdjust(string jsonMessage)
        {
            UserPositionAdjustEnvelope envelope = JsonUtility.FromJson<UserPositionAdjustEnvelope>(jsonMessage);
            if (envelope == null || envelope.user_position_adjust == null) return;

            UserPositionAdjustPayload adjust = envelope.user_position_adjust;
            // Old server format (z only, no flags) -> only z
            bool legacyZOnly = !adjust.has_x && !adjust.has_y && !adjust.has_z;

            if (adjust.has_x) positionOffset.x = adjust.x;
            if (adjust.has_y) positionOffset.y = adjust.y;
            if (adjust.has_z || legacyZOnly) positionOffset.z = adjust.z;

            Debug.Log($"[HeightCalibration] Applying Position Offset: {positionOffset} reason={adjust.reason}");
            ApplyAll();
        }

        private void ApplyHeights(int h_chen, int h_3in1, int h_hollow)
        {
            Debug.Log($"[HeightCalibration] Applying Height Offsets: Chen={h_chen}, 3in1={h_3in1}, Hollow={h_hollow}");

            heightChen = h_chen;
            height3in1 = h_3in1;
            heightHollow = h_hollow;
            ApplyAll();
        }

        // Final local position = initial + position offset + height offset (y)
        private void ApplyAll()
        {
            ApplyToList(chenyuhui, heightChen);
            ApplyToList(obj3in1, height3in1);
            ApplyToList(hollow, heightHollow);
        }

        private void ApplyToList(List<GameObject> objects, int height)
        {
            if (objects == null) return;

            Vector3 offset = positionOffset + Vector3.up * (height * heightScale);
            foreach (GameObject obj in objects)
            {
                if (obj == null) continue;

                Transform t = obj.transform;
                // Objects added to the list after Start use their position at first apply as initial
                if (!initialLocalPositions.TryGetValue(t, out Vector3 initial))
                {
                    initial = t.localPosition;
                    initialLocalPositions[t] = initial;
                }
                t.localPosition = initial + offset;
            }
        }

        private void RecordInitialPositions(List<GameObject> objects)
        {
            if (objects == null) return;

            foreach (GameObject obj in objects)
            {
                if (obj != null && !initialLocalPositions.ContainsKey(obj.transform))
                {
                    initialLocalPositions[obj.transform] = obj.transform.localPosition;
                }
            }
        }

        // Simple helper to extract int value from JSON string by key
        // Finds "key": 123
        private int ExtractInt(string json, string key)
        {
            try
            {
                string searchKey = $"\"{key}\":";
                int start = json.IndexOf(searchKey);
                if (start == -1) return 0;

                start += searchKey.Length;

                // Find end (comma or close brace)
                int endComma = json.IndexOf(',', start);
                int endBrace = json.IndexOf('}', start);

                int end = (endComma == -1) ? endBrace : (endBrace == -1 ? endComma : Math.Min(endComma, endBrace));

                if (end == -1) return 0;

                string valStr = json.Substring(start, end - start).Trim();
                return int.Parse(valStr);
            }
            catch
            {
                return 0;
            }
        }
    }

    [Serializable]
    public class HeightCalibPayload
    {
        public string message_type;
        public int chenyuhui_height;
        public int hollow_height;
        // public int 3in1_height; // INVALID in C#, handled manually
    }
}
