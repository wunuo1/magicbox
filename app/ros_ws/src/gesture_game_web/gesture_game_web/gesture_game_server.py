import asyncio
import json
import math
import mimetypes
import pathlib
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import rclpy
from ai_msgs.msg import PerceptionTargets
from rclpy.node import Node
import websockets

GESTURE_NAMES = {
    2: "ThumbUp",
    3: "Victory",
    4: "Mute",
    5: "Palm",
    11: "Okay",
    12: "ThumbLeft",
    13: "ThumbRight",
    14: "Awesome",
    15: "PinchMove",
    16: "PinchRotateAntiClockwise",
    17: "PinchRotateClockwise",
}

FLAP_GESTURES = {"Palm", "ThumbUp", "Victory", "Okay", "Awesome"}


class WebRootHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, directory=None, **kwargs):
        super().__init__(*args, directory=str(directory), **kwargs)

    def log_message(self, fmt, *args):
        pass

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()


class GestureFlappyServer(Node):
    def __init__(self):
        super().__init__("gesture_game_server")
        self.topic = self.declare_parameter("topic", "/tros_perc_fusion").value
        self.http_port = int(self.declare_parameter("http_port", 8088).value)
        self.ws_port = int(self.declare_parameter("ws_port", 8765).value)
        self.web_dir = pathlib.Path(__file__).with_name("web")
        self._ws_clients = set()
        self.loop = asyncio.new_event_loop()
        self._ws_stop_future = None
        self._ws_thread = None
        self.last_gesture = None

        self.create_subscription(PerceptionTargets, self.topic, self.on_gesture_msg, 10)
        self.start_http_server()
        self.start_ws_server()
        self.get_logger().info(
            f"Gesture flappy page: http://0.0.0.0:{self.http_port}/index.html, "
            f"topic={self.topic}, websocket={self.ws_port}"
        )

    def start_http_server(self):
        handler = lambda *args, **kwargs: WebRootHandler(*args, directory=self.web_dir, **kwargs)
        self.httpd = ThreadingHTTPServer(("0.0.0.0", self.http_port), handler)
        thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        thread.start()

    def start_ws_server(self):
        def run_loop():
            asyncio.set_event_loop(self.loop)
            try:
                self.loop.run_until_complete(self.ws_main())
            finally:
                pending = [task for task in asyncio.all_tasks(self.loop) if not task.done()]
                for task in pending:
                    task.cancel()
                if pending:
                    self.loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                self.loop.close()

        self._ws_thread = threading.Thread(target=run_loop, daemon=True)
        self._ws_thread.start()

    async def ws_main(self):
        async with websockets.serve(self.ws_handler, "0.0.0.0", self.ws_port):
            self._ws_stop_future = self.loop.create_future()
            await self._ws_stop_future

    async def ws_handler(self, websocket):
        self._ws_clients.add(websocket)
        await websocket.send(json.dumps({"type": "hello", "topic": self.topic}))
        try:
            await websocket.wait_closed()
        finally:
            self._ws_clients.discard(websocket)

    @staticmethod
    def target_area(target):
        hand_areas = [
            int(roi.rect.width) * int(roi.rect.height)
            for roi in target.rois
            if roi.type == "hand"
        ]
        if hand_areas:
            return max(hand_areas)
        all_areas = [int(roi.rect.width) * int(roi.rect.height) for roi in target.rois]
        return max(all_areas) if all_areas else 0

    @staticmethod
    def largest_roi(target):
        rois = [roi for roi in target.rois if roi.type == "hand"] or list(target.rois)
        if not rois:
            return None
        return max(rois, key=lambda roi: int(roi.rect.width) * int(roi.rect.height))

    @staticmethod
    def gesture_attributes(target):
        return [attr for attr in target.attributes if attr.type == "gesture"]

    def on_gesture_msg(self, msg):
        candidates = []
        for target in msg.targets:
            attrs = self.gesture_attributes(target)
            if attrs:
                candidates.append((self.target_area(target), target, attrs))
        if not candidates:
            return

        area, target, attrs = max(candidates, key=lambda item: item[0])
        roi = self.largest_roi(target)
        attr = max(attrs, key=lambda item: item.confidence)
        value = int(math.floor(float(attr.value) + 0.5))
        name = GESTURE_NAMES.get(value, f"Unknown({value})")
        event = {
            "type": "gesture",
            "name": name,
            "value": value,
            "confidence": round(float(attr.confidence), 4),
            "track_id": int(target.track_id),
            "target_type": target.type,
            "hand_area": int(area),
            "selected": "largest_hand",
            "flap": name in FLAP_GESTURES,
        }
        if roi is not None:
            event["hand_center"] = {
                "x": int(roi.rect.x_offset) + int(roi.rect.width) / 2.0,
                "y": int(roi.rect.y_offset) + int(roi.rect.height) / 2.0,
                "width": int(roi.rect.width),
                "height": int(roi.rect.height),
            }
        self.last_gesture = event
        self.get_logger().info(
            f"largest_hand gesture={name} value={value} confidence={attr.confidence:.3f} "
            f"area={area} flap={event['flap']} track_id={target.track_id}"
        )
        self.broadcast(event)

    def broadcast(self, event):
        if not self._ws_clients:
            return
        message = json.dumps(event)
        for client in list(self._ws_clients):
            asyncio.run_coroutine_threadsafe(client.send(message), self.loop)

    def destroy_node(self):
        if hasattr(self, "httpd"):
            self.httpd.shutdown()
            self.httpd.server_close()
        if hasattr(self, "loop"):
            def stop_ws_server():
                for client in list(self._ws_clients):
                    self.loop.create_task(client.close())
                if self._ws_stop_future is not None and not self._ws_stop_future.done():
                    self._ws_stop_future.set_result(None)

            if self.loop.is_running():
                self.loop.call_soon_threadsafe(stop_ws_server)
        if self._ws_thread is not None:
            self._ws_thread.join(timeout=2.0)
        super().destroy_node()


def main():
    mimetypes.add_type("text/javascript", ".js")
    rclpy.init()
    node = None
    try:
        node = GestureFlappyServer()
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        if node is not None:
            node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()


if __name__ == "__main__":
    main()
