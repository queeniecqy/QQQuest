using System.Collections;
using System.Collections.Generic;
using UnityEngine;

using System;

namespace MultiPlayer {
    [System.Serializable]
    public class ToServerBasic : GM.JsonFuncBase {
        public long timestamp;
        public string device_id;

        public ToServerBasic() {
            SetDeviceID("");
            UpdateTimestamp();
        }

        public void SetDeviceID(string id) {
            device_id = id;
        }

        public void UpdateTimestamp() {
            timestamp = ((DateTimeOffset)DateTime.Now).ToUnixTimeSeconds();
        }
    }

    [System.Serializable]
    public class HeartbeatData : ToServerBasic {
        public int chapter;
        public string message = "";
        public Vector3 head_position;
        // public Vector3 head_forward;
        public Vector3 left_hand_position;
        // public Vector3 left_hand_forward;
        public Vector3 right_hand_position;
        // public Vector3 right_hand_forward;
        public bool left_hand_available;
        public bool right_hand_available;
        public HeadsetHeightData headset_height;
        public bool mruk_visualization_requested;
        public bool mruk_visualization_visible;
        public bool mruk_visualization_ready;

        public HeartbeatData(string id = "") {
            SetDeviceID(id);
            SetChapter(-1);
            UpdateData(Vector3.zero, Vector3.zero, false, Vector3.zero, false);
        }

        public void SetChapter(int val) {
            chapter = val;
        }

        public void UpdateData(Vector3 hPos, Vector3 rhPos, bool rhValid, Vector3 lhPos, bool lhValid) {
            head_position = hPos;
            left_hand_position = lhPos;
            right_hand_position = rhPos;
            left_hand_available = lhValid;
            right_hand_available = rhValid;

            UpdateTimestamp();
        }

        public void SetMessage(string msg) {
            message = msg;
        }

        public void PrintDebug() {
            Debug.Log($"> <color=cyan>[Player] {device_id}</color> | H (x, y, z) = ({head_position.x}, {head_position.y}, {head_position.z})");
        }
    }

    [System.Serializable]
    public class HeartbeatPayload : SocketPayloadBasic {

        public HeartbeatData heartbeat;

        public HeartbeatPayload(string id = "") {
            SetupMessageType(SocketMsgType.ToServer.Heartbeat);
            heartbeat = new HeartbeatData(id);
        }

        public void UpdateHeartbeatData(HeartbeatData val) {
            heartbeat = val;
        }
    }

    [System.Serializable]
    public class ReadyToMoveData : ToServerBasic {
        public int chapter;

        public ReadyToMoveData(string id = "") {
            SetDeviceID(id);
            SetChapter(-1);
        }

        public void SetChapter(int val) {
            chapter = val;
        }

        public void UpdateData(int chapterVal) {
            SetChapter(chapterVal);
            UpdateTimestamp();
        }
    }

    [System.Serializable]
    public class ReadyToMovePayload : SocketPayloadBasic {
        public ReadyToMoveData ready_to_move;

        public ReadyToMovePayload(string id = "") {
            SetupMessageType(SocketMsgType.ToServer.ReadyToMove);
            ready_to_move = new ReadyToMoveData(id);
        }
    }

    [System.Serializable]
    public class ShotData : ToServerBasic {
        public Vector3 position;
        public Vector3 direction;

        public ShotData(string id) {
            SetDeviceID(id);
            UpdateTimestamp();
            UpdateShoot(Vector3.zero, Vector3.forward);
        }

        public void UpdateShoot(Vector3 pos, Vector3 dir) {
            position = pos;
            direction = dir;
        }
    }

    [System.Serializable]
    public class ShotPayload : SocketPayloadBasic {
        public ShotData shot_event;

        public ShotPayload(string id) {
            SetupMessageType(SocketMsgType.ToServer.ShotEvent);
            shot_event = new ShotData(id);
        }
    }

    [System.Serializable]
    public class LanternData : ToServerBasic {
        public int lantern_id = 0;
        public Vector3[] postions;

        public LanternData(string id) {
            SetDeviceID(id);
            UpdateTimestamp();
            UpdateLantern(0, new Vector3[0]);
        }

        public void UpdateLantern(int lID, Vector3[] pts) {
            lantern_id = lID;
            postions = pts;
        }
    }

    [System.Serializable]
    public class LanternPayload : SocketPayloadBasic {
        public LanternData lantern;

        public LanternPayload(string id) {
            SetupMessageType(SocketMsgType.ToServer.Lantern);
            lantern = new LanternData(id);
        }
    }

    [System.Serializable]
    public class QAData : ToServerBasic {
        public int question_id = 0;
        public int state_int = 0;
        public bool state_bool = false;

        public QAData(string id) {
            SetDeviceID(id);
            UpdateTimestamp();
            UpdateQA(0, 0, false);
        }

        public void UpdateQA(int qaID, int status, bool val) {
            question_id = qaID;
            state_int = status;
            state_bool = val;
        }
    }

    [System.Serializable]
    public class QAPayload : SocketPayloadBasic {
        public QAData qa;

        public QAPayload(string id) {
            SetupMessageType(SocketMsgType.ToServer.ShotEvent);
            qa = new QAData(id);
        }
    }

    [System.Serializable]
    public class ResumeQAPayload : SocketPayloadBasic {
        public bool resume_qa = false;

        public ResumeQAPayload(string id, bool val = false) {
            SetupMessageType(SocketMsgType.ToServer.ResumeQA);
            resume_qa = val;
        }
    }
}
