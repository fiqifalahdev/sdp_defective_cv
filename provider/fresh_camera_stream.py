import os
import cv2
import time
import threading

class FreshCameraStream:
    def __init__(self, url: str):
        # Paksa protokol TCP dan matikan internal buffer FFMPEG sebisa mungkin
        os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = "rtsp_transport;tcp|fflags;nobuffer|flags;low_delay"
        self.cap = cv2.VideoCapture(url, cv2.CAP_FFMPEG)
        self.cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        
        self.ok = False
        self.frame = None
        self.stopped = False
        self.lock = threading.Lock()

        if self.cap.isOpened():
            self.ok, self.frame = self.cap.read()

    def isOpened(self) -> bool:
        return self.cap.isOpened()

    def start(self):
        # Jalankan pembacaan frame terus-menerus di background
        t = threading.Thread(target=self._update, daemon=True)
        t.start()
        return self

    def _update(self):
        while not self.stopped:
            if not self.cap.isOpened():
                self.ok = False
                time.sleep(0.1)
                continue
            
            # Sedot frame terbaru secepat kamera mengirimnya (membuang frame lama)
            ok, frame = self.cap.read()
            with self.lock:
                self.ok = ok
                if ok:
                    self.frame = frame

    def read(self):
        with self.lock:
            if not self.ok or self.frame is None:
                return False, None
            # Kembalikan salinan frame paling segar saat ini
            return True, self.frame.copy()

    def release(self):
        self.stopped = True
        time.sleep(0.05)
        self.cap.release()
