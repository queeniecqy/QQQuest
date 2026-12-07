using UnityEngine;
using System;
using System.Collections;
using Meta.XR.MRUtilityKit;

namespace MultiPlayer
{
    /// <summary>
    /// Moves the MRUK room and every virtual object together, relative to the real room, when the
    /// room scan has drifted. The server sends space_adjust { x, y, z, yaw }: how far the whole
    /// virtual world moves, in meters and degrees, measured from where the scan put it. Values
    /// replace the previous ones, so all zeros restores the scan. Corrections are not saved: every
    /// launch starts from where the scan put the room.
    ///
    /// Moving the virtual world by D is the same as moving OVRCameraRig/TrackingSpace by D's
    /// inverse, so this changes only the tracking space; MRUKMapper, [VirtualMover] and the
    /// presets keep working unchanged. OVRSpatialAnchor content (TableAnchorCalibrator) is
    /// locked to the real world and stays where it is.
    ///
    /// Axes follow the front WALL_ART: z along its normal (out of the wall), x along the wall,
    /// y up. Yaw turns around the WALL_ART, positive = clockwise seen from above.
    /// </summary>
    public class SpaceCorrectionClient : MonoBehaviour
    {
        public const string MessageType = "space_adjust";
        // Earlier builds saved the last correction under this PlayerPrefs key; now only deleted
        private const string LegacyPrefsKey = "space_adjust";

        [Tooltip("Empty = the OVRCameraRig in the scene.")]
        public OVRCameraRig cameraRig = null;

        [Tooltip("Its front WALL_ART gives the axes and the yaw pivot. Empty = CoPlayerSocketMgr's Space Calibration Mapper.")]
        public AweTest.MRUKMapper mapper = null;

        [Tooltip("Once the MRUK scene is loaded, how long to wait for MRUKMapper to complete location " +
                 "(realtime seconds). After that the correction is applied anyway, using the MRUKMapper " +
                 "transform (or the world) for the axes instead of the WALL_ART.")]
        public float mapperWaitSeconds = 3f;

        private CoPlayerSocketMgr socketMgr;
        private string deviceId;

        // Tracking space pose before any correction; every correction is applied relative to it
        private Vector3 trackingSpaceStartPos;
        private Quaternion trackingSpaceStartRot;

        private SpaceAdjustPayload current = null;
        private Coroutine waitRoutine = null;
        private MonoBehaviour waitHost = null;
        // Set once MRUKMapper has timed out, so later corrections don't wait for it again
        private bool skipMapperWait = false;

        void Start()
        {
            deviceId = GM.Utils.ShortDeviceID();

            if (cameraRig == null) cameraRig = FindFirstObjectByType<OVRCameraRig>();
            if (cameraRig == null || cameraRig.trackingSpace == null)
            {
                Debug.LogError("[SpaceCorrection] OVRCameraRig / TrackingSpace not found!");
                enabled = false;
                return;
            }
            trackingSpaceStartPos = cameraRig.trackingSpace.position;
            trackingSpaceStartRot = cameraRig.trackingSpace.rotation;

            socketMgr = CoPlayerSocketMgr.Instance;
            if (mapper == null && socketMgr != null) mapper = socketMgr.SpaceCalibrationMapper;
            if (mapper == null) mapper = FindFirstObjectByType<AweTest.MRUKMapper>();

            // Every launch starts from the scan's position: drop a correction an earlier build saved
            if (PlayerPrefs.HasKey(LegacyPrefsKey))
            {
                PlayerPrefs.DeleteKey(LegacyPrefsKey);
                PlayerPrefs.Save();
                Debug.Log("[SpaceCorrection] Removed the saved correction from an earlier build; starting from the scan.");
            }

            if (socketMgr == null)
            {
                Debug.LogError("[SpaceCorrection] CoPlayerSocketMgr instance not found!");
                return;
            }
            socketMgr.OnMessageReceived += OnMessageReceived;
        }

        void OnDestroy()
        {
            if (socketMgr != null)
            {
                socketMgr.OnMessageReceived -= OnMessageReceived;
            }
            StopWaiting();
        }

        // Wait until ready, then apply. The coroutine runs on CoPlayerSocketMgr (always active,
        // DontDestroyOnLoad): this GameObject may be deactivated after Start, which stops its own
        // Update / coroutines while the message subscription keeps working.
        private void ScheduleApply()
        {
            if (waitRoutine != null) return;

            if (!isActiveAndEnabled)
            {
                Debug.LogWarning($"[SpaceCorrection] '{GetPath(transform)}' is inactive or disabled; waiting on CoPlayerSocketMgr instead.");
            }

            waitHost = socketMgr != null && socketMgr.isActiveAndEnabled ? (MonoBehaviour)socketMgr : this;
            if (!waitHost.isActiveAndEnabled)
            {
                Debug.LogError("[SpaceCorrection] No active object to wait on; correction not applied.");
                waitHost = null;
                return;
            }
            waitRoutine = waitHost.StartCoroutine(WaitAndApply());
        }

        private void StopWaiting()
        {
            if (waitRoutine != null && waitHost != null) waitHost.StopCoroutine(waitRoutine);
            waitRoutine = null;
            waitHost = null;
        }

        private IEnumerator WaitAndApply()
        {
            // MRUK places the room anchors with the tracking space of the moment it loads, and
            // MRUKMapper places the content when it locates. Correct only after both, so they
            // share the uncorrected frame and move together.
            string lastWaitReason = null;
            float mrukReadyAt = -1f;
            while (true)
            {
                // Yield first: StartCoroutine runs synchronously up to the first yield, and finishing
                // inside it would leave ScheduleApply holding a finished waitRoutine.
                yield return null;
                if (this == null) yield break;   // destroyed while waiting

                string waitReason = GetWaitReason();
                if (waitReason == null) break;

                // MRUK is loaded and only MRUKMapper is missing: it may never locate (e.g. it logs
                // "Cannot Find MRUK Stuff."), so stop waiting for it after mapperWaitSeconds.
                if (IsMrukReady())
                {
                    if (mrukReadyAt < 0f)
                    {
                        mrukReadyAt = Time.realtimeSinceStartup;
                    }
                    else if (Time.realtimeSinceStartup - mrukReadyAt >= mapperWaitSeconds)
                    {
                        Debug.LogWarning($"[SpaceCorrection] {waitReason} after {mapperWaitSeconds:F1}s; " +
                                         "applying without it (axes from MRUKMapper transform / world).");
                        skipMapperWait = true;
                        break;
                    }
                }

                // Log each time the reason changes, so the log shows which condition is holding it
                if (waitReason != lastWaitReason)
                {
                    Debug.Log($"[SpaceCorrection] Waiting: {waitReason}");
                    lastWaitReason = waitReason;
                }
            }

            waitRoutine = null;
            waitHost = null;
            Apply(current);
        }

        private static string GetPath(Transform t)
        {
            string path = t.name;
            for (Transform p = t.parent; p != null; p = p.parent) path = p.name + "/" + path;
            return path;
        }

        private bool IsReady()
        {
            return GetWaitReason() == null;
        }

        private static bool IsMrukReady()
        {
            MRUK mruk = MRUK.Instance;
            return mruk == null || mruk.IsInitialized;
        }

        // null = ready; otherwise what is still missing
        private string GetWaitReason()
        {
            if (!IsMrukReady()) return "MRUK scene not initialized (MRUK.Instance.IsInitialized = false)";
            if (mapper != null && !skipMapperWait && !mapper.hasCompletedLocation)
                return $"MRUKMapper '{mapper.name}' has not completed location (hasCompletedLocation = false)";
            return null;
        }

        private void OnMessageReceived(string jsonMessage)
        {
            if (!jsonMessage.Contains($"\"{MessageType}\"")) return;

            try
            {
                SpaceAdjustEnvelope envelope = JsonUtility.FromJson<SpaceAdjustEnvelope>(jsonMessage);
                if (envelope == null || envelope.space_adjust == null) return;

                SpaceAdjustPayload adjust = envelope.space_adjust;
                // Each headset drifts on its own; ignore corrections meant for another one
                if (!string.IsNullOrEmpty(adjust.device_id) &&
                    !string.Equals(adjust.device_id, deviceId, StringComparison.OrdinalIgnoreCase))
                {
                    Debug.Log($"[SpaceCorrection] Ignored correction for {adjust.device_id} (this device is {deviceId})");
                    return;
                }

                current = adjust;
                Debug.Log($"[SpaceCorrection] Received {Describe(adjust)}; " +
                          (IsReady() ? "applying now" : "will apply after MRUK scene and MRUKMapper location"));
                ScheduleApply();
            }
            catch (Exception e)
            {
                Debug.LogError($"[SpaceCorrection] Error parsing: {e.Message}");
            }
        }

        private void Apply(SpaceAdjustPayload adjust)
        {
            if (adjust == null) return;

            GetFrame(out Vector3 pivot, out Quaternion axes, out string frameName);

            // D: how the virtual world moves in the room. Turn around the pivot, then shift along the axes.
            Matrix4x4 move = Matrix4x4.Translate(axes * new Vector3(adjust.x, adjust.y, adjust.z))
                           * Matrix4x4.Translate(pivot)
                           * Matrix4x4.Rotate(Quaternion.AngleAxis(adjust.yaw, Vector3.up))
                           * Matrix4x4.Translate(-pivot);
            Matrix4x4 trackingOffset = move.inverse;

            MRUK mruk = MRUK.Instance;
            if (mruk != null && mruk.EnableWorldLock)
            {
                // World lock rewrites the tracking space every frame; it takes the offset from here
                mruk.TrackingSpaceOffset = trackingOffset;
            }
            else
            {
                Matrix4x4 trackingSpace = trackingOffset * Matrix4x4.TRS(trackingSpaceStartPos, trackingSpaceStartRot, Vector3.one);
                cameraRig.trackingSpace.SetPositionAndRotation(trackingSpace.GetPosition(), trackingSpace.rotation);
            }

            Debug.Log($"[SpaceCorrection] Applying {Describe(adjust)} frame={frameName} reason={adjust.reason}");
        }

        // Axes and yaw pivot: the front WALL_ART if MRUKMapper found one, else the mapper itself,
        // else the world. Only the heading is used, so the axes stay level.
        private void GetFrame(out Vector3 pivot, out Quaternion axes, out string frameName)
        {
            Transform frame = mapper != null ? (mapper.FrontWallArt != null ? mapper.FrontWallArt : mapper.transform) : null;
            frameName = frame == null ? "world" : (mapper.FrontWallArt != null ? "WALL_ART" : "MRUKMapper");

            pivot = frame != null ? frame.position : Vector3.zero;
            axes = Quaternion.identity;
            if (frame == null) return;

            Vector3 forward = Vector3.ProjectOnPlane(frame.forward, Vector3.up);
            if (forward.sqrMagnitude > 0.0001f) axes = Quaternion.LookRotation(forward.normalized, Vector3.up);
        }

        private static string Describe(SpaceAdjustPayload adjust)
        {
            return $"x={adjust.x:F3} y={adjust.y:F3} z={adjust.z:F3} yaw={adjust.yaw:F2}";
        }
    }

    [Serializable]
    public class SpaceAdjustEnvelope
    {
        public string message_type;
        public SpaceAdjustPayload space_adjust;
    }

    [Serializable]
    public class SpaceAdjustPayload
    {
        public string device_id;
        public float x;
        public float y;
        public float z;
        public float yaw;
        public string reason;
    }
}
