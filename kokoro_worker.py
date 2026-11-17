# 台灣樞紐：英文語音改用 Kokoro（聲音比 MeloTTS 成熟，英文發音也比較準）
# Kokoro 跟 MeloTTS 需要的套件版本會打架，所以裝在另一個虛擬環境（~/venv-kokoro），
# 由 make_audio.py 啟動這支程式，一行一個工作：
#   輸入  {"text": "...", "out": "/tmp/x.wav"}
#   輸出  {"ok": true} 或 {"ok": false, "error": "..."}
# 用法：python kokoro_worker.py <聲音> <速度>，例如 am_michael 1.0
import sys

PROTO = sys.stdout          # 只有回報結果用 stdout；套件印的東西一律導到 stderr，才不會打亂溝通
sys.stdout = sys.stderr

import json, wave
import numpy as np
from kokoro import KPipeline

voice = sys.argv[1] if len(sys.argv) > 1 else "am_michael"
speed = float(sys.argv[2]) if len(sys.argv) > 2 else 1.0
pipe = KPipeline(lang_code=voice[0])      # 聲音名稱第一個字母：a 美式英文、b 英式英文
pipe.load_voice(voice)


def reply(o):
    PROTO.write(json.dumps(o) + "\n")
    PROTO.flush()


reply({"ok": True, "ready": True, "voice": voice})
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    try:
        job = json.loads(line)
        parts = []
        for _, _, audio in pipe(job["text"], voice=voice, speed=speed):
            if audio is None:
                continue
            a = audio.detach().cpu().numpy() if hasattr(audio, "detach") else np.asarray(audio)
            parts.append(a)
            parts.append(np.zeros(int(24000 * 0.15), dtype=np.float32))   # 句子之間停 0.15 秒
        if not parts:
            raise RuntimeError("no audio")
        pcm = (np.clip(np.concatenate(parts[:-1]), -1.0, 1.0) * 32767).astype(np.int16)
        with wave.open(job["out"], "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(24000)
            w.writeframes(pcm.tobytes())
        reply({"ok": True})
    except Exception as e:
        reply({"ok": False, "error": repr(e)[:300]})
