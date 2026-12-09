from dataclasses import dataclass, asdict
from pathlib import Path
import json
import traceback

@dataclass
class Part:
    number: int
    text: str
    status: str = "QUEUED"
    output: str = ""
    error: str = ""

class QueueManager:
    def __init__(self, project_file):
        self.project_file = Path(project_file)
        self.parts = []
        self.voice_wav = ""
        self.voice_transcript = ""
        self.output_dir = ""
        self._stop = False
        self._pause = False

    def add_parts(self, texts):
        start = len(self.parts) + 1
        for i, text in enumerate(texts, start):
            self.parts.append(Part(i, text))

    def request_pause(self):
        self._pause = True

    def resume(self):
        self._pause = False

    def request_stop(self):
        self._stop = True

    def reset_runtime_flags(self):
        self._stop = False

    def save(self):
        data = {
            "voice_wav": self.voice_wav,
            "voice_transcript": self.voice_transcript,
            "output_dir": self.output_dir,
            "parts": [asdict(p) for p in self.parts],
        }
        self.project_file.parent.mkdir(parents=True, exist_ok=True)
        self.project_file.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

    def load(self):
        data = json.loads(self.project_file.read_text(encoding="utf-8"))
        self.voice_wav = data.get("voice_wav", "")
        self.voice_transcript = data.get("voice_transcript", "")
        self.output_dir = data.get("output_dir", "")
        self.parts = [Part(**p) for p in data.get("parts", [])]

    def failed_parts(self):
        return [p for p in self.parts if p.status == "FAILED"]

    def pending_parts(self):
        return [p for p in self.parts if p.status in ("QUEUED", "FAILED")]
