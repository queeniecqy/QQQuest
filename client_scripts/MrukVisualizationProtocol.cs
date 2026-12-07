using System;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;

namespace MultiPlayer
{
    public static class MrukVisualizationProtocol
    {
        public const string CommandType = "mruk_visualization";

        // true means the packet addresses this headset, even if its body needs an error reply.
        public static bool TryParse(string json, string deviceId, out MrukVisualizationCommand command, out string error)
        {
            command = new MrukVisualizationCommand();
            error = null;
            if (string.IsNullOrWhiteSpace(json)) return false;
            JObject envelope;
            try { envelope = JObject.Parse(json); }
            catch (JsonException) { return false; }
            if (envelope["message_type"]?.Type != JTokenType.String ||
                (string)envelope["message_type"] != CommandType) return false;
            var body = envelope[CommandType] as JObject;
            if (body == null) { error = "invalid_payload"; return true; }
            var target = body["device_id"];
            if (target != null && target.Type != JTokenType.String && target.Type != JTokenType.Null)
            { error = "invalid_device_id"; return true; }
            command.device_id = (string)target;
            if (!string.IsNullOrEmpty(command.device_id) &&
                !string.Equals(command.device_id, deviceId, StringComparison.OrdinalIgnoreCase)) return false;
            var id = body["request_id"];
            if (id != null && id.Type != JTokenType.String && id.Type != JTokenType.Null)
            { error = "invalid_request_id"; return true; }
            command.request_id = (string)id ?? "";
            if (command.request_id.Length > 128) { error = "invalid_request_id"; return true; }
            if (body["visible"]?.Type != JTokenType.Boolean)
            { error = "visible_must_be_boolean"; return true; }
            command.visible = (bool)body["visible"];
            return true;
        }
    }

    [Serializable]
    public class MrukVisualizationCommand
    {
        public string device_id;
        public string request_id;
        public bool visible;
    }

    [Serializable]
    public class MrukVisualizationStatePayload
    {
        public string message_type = "mruk_visualization_state";
        public MrukVisualizationState mruk_visualization_state = new MrukVisualizationState();
    }

    [Serializable]
    public class MrukVisualizationState
    {
        public string device_id;
        public string request_id;
        public long timestamp_ms;
        public bool requested_visible;
        public bool visible;
        public bool ready;
        public int mesh_count;
        public string status;
        public string error;
    }
}
