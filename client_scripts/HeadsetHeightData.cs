using System;
using AweTest;
using Meta.XR.MRUtilityKit;
using UnityEngine;

namespace MultiPlayer
{
    [Serializable]
    public class HeadsetHeightData
    {
        public long timestamp_ms;
        public bool tracking_valid;
        public string tracking_origin = "unknown";
        public bool located;
        public bool head_height_tracking_valid;
        public float head_height_tracking_m;
        public bool head_height_mruk_valid;
        public float head_height_mruk_m;
        public float floor_offset_tracking_m;

        public static HeadsetHeightData Sample(OVRCameraRig rig, MRUKMapper mapper)
        {
            var data = new HeadsetHeightData
            {
                timestamp_ms = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds(),
                located = mapper != null && mapper.hasCompletedLocation
            };
            if (OVRManager.instance == null || rig == null || rig.centerEyeAnchor == null || rig.trackingSpace == null)
                return data;

            var origin = OVRManager.instance.trackingOriginType;
            data.tracking_origin = origin.ToString();
            data.tracking_valid = OVRManager.isHmdPresent &&
                OVRPlugin.GetNodePositionTracked(OVRPlugin.Node.EyeCenter) &&
                OVRPlugin.GetNodeOrientationTracked(OVRPlugin.Node.EyeCenter);
            if (!data.tracking_valid) return data;

            // Use the actual eye anchor, not HeadRealCenter or the relocated virtual-world origin.
            data.head_height_tracking_valid = origin == OVRManager.TrackingOrigin.FloorLevel ||
                                              origin == OVRManager.TrackingOrigin.Stage;
            if (data.head_height_tracking_valid)
                data.head_height_tracking_m = rig.trackingSpace.InverseTransformPoint(rig.centerEyeAnchor.position).y;

            MRUK mruk = MRUK.Instance;
            MRUKRoom room = mruk != null && mruk.IsInitialized ? mruk.GetCurrentRoom() : null;
            if (room == null || room.FloorAnchor == null) return data;
            Transform floor = room.FloorAnchor.transform;
            // MRUK plane geometry lies in local XY, so forward is its normal (not transform.up).
            Vector3 normal = floor.forward;
            if (Vector3.Dot(normal, Vector3.up) < 0) normal = -normal;
            data.head_height_mruk_valid = true;
            data.head_height_mruk_m = Vector3.Dot(rig.centerEyeAnchor.position - floor.position, normal);
            data.floor_offset_tracking_m = rig.trackingSpace.InverseTransformPoint(floor.position).y;
            return data;
        }
    }
}
