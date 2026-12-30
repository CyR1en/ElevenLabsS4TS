"""Values and steps that the interface tests share."""

import json

from PySide6.QtCore import Qt

WAV = b"RIFF\x25\x00\x00\x00WAVEfmt " + bytes(40)
MP3 = b"ID3" + bytes(36)
MOUSE = Qt.MouseButton.LeftButton
KEY = "sk_offline_test_key"
CABLE = json.dumps(["CoreAudio", "BlackHole 2ch"])


def said(window):
    return [line.text.text() for line in window.history.lines]


def say(window, qtbot, text):
    window.editor.setPlainText(text)
    qtbot.mouseClick(window.speak, MOUSE)
    qtbot.waitUntil(lambda: not window.session.busy)
