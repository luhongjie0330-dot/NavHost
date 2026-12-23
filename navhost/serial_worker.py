"""串口读取线程：基于 pyserial 的异步收发。"""
from __future__ import annotations

import threading
from dataclasses import dataclass

import serial
from PySide6.QtCore import QThread, Signal


@dataclass
class SerialSettings:
    port: str = "COM1"
    baudrate: int = 115200
    bytesize: int = 8
    parity: str = "N"  # N / E / O / M / S
    stopbits: float = 1.0
    flow: str = "none"  # none / rtscts / xonxoff
    timeout: float = 0.05


class SerialWorker(QThread):
    bytes_received = Signal(bytes)
    error_occurred = Signal(str)
    opened = Signal(str)
    closed = Signal()

    def __init__(self, settings: SerialSettings, parent=None) -> None:
        super().__init__(parent)
        self.settings = settings
        self._serial: serial.Serial | None = None
        self._running = False
        self._write_lock = threading.Lock()

    def run(self) -> None:  # noqa: D401
        s = self.settings
        self._running = True
        try:
            kwargs = dict(
                port=s.port,
                baudrate=int(s.baudrate),
                bytesize=int(s.bytesize),
                parity=s.parity,
                stopbits=float(s.stopbits),
                timeout=s.timeout,
                write_timeout=0.5,
            )
            if s.flow == "rtscts":
                kwargs["rtscts"] = True
            elif s.flow == "xonxoff":
                kwargs["xonxoff"] = True
            ser = serial.Serial(**kwargs)
        except Exception as exc:  # pyserial 抛出多种异常类型
            self._running = False
            self.error_occurred.emit(f"打开串口 {s.port} 失败：{exc}")
            self.closed.emit()
            return

        self._serial = ser
        self.opened.emit(s.port)
        try:
            while self._running:
                try:
                    waiting = ser.in_waiting
                except Exception:
                    waiting = 0
                data = ser.read(waiting if waiting > 0 else 1)
                if data:
                    self.bytes_received.emit(bytes(data))
        except Exception as exc:
            if self._running:
                self.error_occurred.emit(f"串口读取异常：{exc}")
        finally:
            with self._write_lock:
                try:
                    ser.close()
                except Exception:
                    pass
                self._serial = None
            self._running = False
            self.closed.emit()

    def write(self, data: bytes) -> bool:
        with self._write_lock:
            ser = self._serial
            if ser is None or not ser.is_open:
                return False
            try:
                ser.write(data)
                ser.flush()
                return True
            except Exception as exc:
                self.error_occurred.emit(f"串口发送失败：{exc}")
                return False

    def stop(self) -> None:
        self._running = False
