# 台灣樞紐：用 MeloTTS 產生新聞摘要語音和每日 Podcast，轉成 MP3 存進 R2
# 由 GitHub Actions 執行（.github/workflows/audio.yml），也可以在自己的 Linux 電腦上跑
#
# 需要的環境變數（GitHub 倉庫 Settings → Secrets → Actions）：
#   AUDIO_KEY             跟網站 wrangler secret AUDIO_KEY 同一串
#   R2_ACCOUNT_ID         R2 endpoint 網址中間那串
#   R2_ACCESS_KEY_ID      R2 API token 的 Access Key ID
#   R2_SECRET_ACCESS_KEY  R2 API token 的 Secret Access Key
# 可以不設的：SITE（預設 https://taiwanhubnews.com）、R2_BUCKET（預設 taiwanhubnews-media）、
#             MAX_MINUTES（預設 45）、CONVERT_LIMIT（每次把幾個舊 WAV 轉成 MP3，預設 150）、EN_SPEAKER（預設 EN-US）
#             EN_ENGINE（英文用 kokoro 或 melo，預設 kokoro）、EN_VOICE（Kokoro 的聲音，預設 am_michael）、
#             KOKORO_PY（Kokoro 虛擬環境的 python，預設 ~/venv-kokoro/bin/python）
import os, re, sys, time, json, shutil, subprocess, tempfile
import requests, boto3

SITE = os.environ.get("SITE", "https://taiwanhubnews.com").rstrip("/")
KEY = os.environ["AUDIO_KEY"]
BUCKET = os.environ.get("R2_BUCKET", "taiwanhubnews-media")
MAX_SEC = float(os.environ.get("MAX_MINUTES", "45")) * 60
CONVERT_LIMIT = int(os.environ.get("CONVERT_LIMIT", "150"))
EN_SPEAKER = os.environ.get("EN_SPEAKER", "EN-US")
EN_ENGINE = os.environ.get("EN_ENGINE", "kokoro").lower()
EN_VOICE = os.environ.get("EN_VOICE", "am_michael")
KOKORO_PY = os.path.expanduser(os.environ.get("KOKORO_PY", "~/venv-kokoro/bin/python"))
T0 = time.time()
TMP = tempfile.mkdtemp(prefix="thaudio-")
HDR = {"X-Audio-Key": KEY, "User-Agent": "taiwanhub-audio/1.0"}

def r2_account_id(v):
    # 不管存的是純 ID，還是整個 endpoint 網址（https://xxxx.r2.cloudflarestorage.com/…），都只取出中間那串 ID
    v = v.strip().strip("/")
    v = re.sub(r"^[a-z]+:/+", "", v, flags=re.I)
    v = v.split("/")[0]
    v = re.sub(r"\.r2\.cloudflarestorage\.com$", "", v, flags=re.I)
    v = v.split(".")[0]
    if not re.fullmatch(r"[0-9a-f]{32}", v):
        sys.exit("R2_ACCOUNT_ID 看起來不對（應該是 32 個英數字），請到 GitHub Secrets 檢查")
    return v


def r2_key(name, length):
    # 金鑰前後常會不小心多帶空白或換行；長度不對通常是貼錯欄位（例如把 Token value 當成 Secret Access Key）
    v = os.environ[name].strip()
    if not re.fullmatch(r"[0-9a-f]{%d}" % length, v):
        sys.exit("%s 看起來不對：應該是 %d 個英數字，現在是 %d 個字。請到 Cloudflare R2 的 API token 頁面重新複製，"
                 "R2_ACCESS_KEY_ID 用「Access Key ID」，R2_SECRET_ACCESS_KEY 用「Secret Access Key」，不要用「Token value」" % (name, length, len(v)))
    return v


from botocore.config import Config
s3 = boto3.client(
    "s3",
    endpoint_url="https://%s.r2.cloudflarestorage.com" % r2_account_id(os.environ["R2_ACCOUNT_ID"]),
    aws_access_key_id=r2_key("R2_ACCESS_KEY_ID", 32),
    aws_secret_access_key=r2_key("R2_SECRET_ACCESS_KEY", 64),
    region_name="auto",
    # 新版 boto3 預設會加 R2 不支援的檢查碼表頭，關掉比較保險
    config=Config(signature_version="s3v4", request_checksum_calculation="when_required", response_checksum_validation="when_required"),
)


def log(*a):
    print("[%4.0fs]" % (time.time() - T0), *a, flush=True)


def time_left():
    return MAX_SEC - (time.time() - T0)


def run(cmd):
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def to_mp3(src, dst):
    # 語音用單聲道 64kbps，一分鐘約 0.5 MB（原本的 WAV 一分鐘約 5 MB）
    run(["ffmpeg", "-y", "-loglevel", "error", "-i", src, "-ac", "1", "-ar", "44100", "-b:a", "64k", dst])


def to_wav(src, dst):
    run(["ffmpeg", "-y", "-loglevel", "error", "-i", src, "-ac", "1", "-ar", "44100", "-c:a", "pcm_s16le", dst])


def seconds(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                         check=True, capture_output=True, text=True).stdout.strip()
    return float(out or 0)


def upload(path, key):
    s3.upload_file(path, BUCKET, key, ExtraArgs={"ContentType": "audio/mpeg", "CacheControl": "public, max-age=86400"})
    return os.path.getsize(path)


def api_get(path):
    r = requests.get(SITE + path, headers=HDR, timeout=60)
    r.raise_for_status()
    return r.json()


def api_post(path, body):
    r = requests.post(SITE + path, headers=HDR, json=body, timeout=60)
    r.raise_for_status()
    return r.json()


# ---------- 簡體轉繁體（台灣用語）：中文 Podcast 的節目說明、網站上的 Podcast 網頁要用繁體 ----------
# 套件 opencc-python-reimplemented 由 audio.yml 安裝；萬一沒裝到也不會出錯，只是先不轉
try:
    from opencc import OpenCC
    try:
        _cc = OpenCC("s2twp")
    except Exception:
        _cc = OpenCC("s2twp.json")
except Exception as e:
    _cc = None
    print("opencc not available:", repr(e)[:200], flush=True)
# 跟網站上的轉換一樣，再修掉幾個台灣不這樣用的字
FIX = [("稽核", "審核"), ("登錄", "登入"), ("覈", "核"), ("臺", "台"), ("釋出", "發布"), ("回復", "回覆"), ("賬", "帳")]


def to_trad(t):
    if not _cc or not t:
        return t
    t = _cc.convert(t)
    for a, b in FIX:
        t = t.replace(a, b)
    return t


def add_trad(items):
    # 每則新聞的重點 p 是簡體，另外存一份繁體 pt（簡體網頁還是用 p）
    if _cc:
        for it in items:
            if it.get("p"):
                it["pt"] = to_trad(it["p"])
    return items


def fix_old_podcasts():
    # 以前做好的中文集數還沒有繁體，補上
    if not _cc:
        return
    try:
        eps = api_get("/audiojob/podcast-fix").get("episodes", [])
        for e in eps:
            api_post("/audiojob/podcast-items", {"day": e["day"], "lang": e["lang"], "items": add_trad(e["items"])})
        log("traditional chinese added to", len(eps), "old episodes")
    except Exception as e:
        log("fix old podcasts FAILED", repr(e)[:300])


# ---------- 念不準的字：念之前換成照發音的拼法（只影響聲音，網站上的文字不變）----------
PRON_EN = [
    (r"\bASEAN\b", "Ah-see-ahn"),
    (r"\bTakaichi\b", "Tah-kah-ee-chee"),
    (r"\bSanae\b", "Sah-nah-eh"),
    (r"\bKihara\b", "Kee-hah-rah"),
]
PRON_ZH = [
    (r"(?<![A-Za-z])ASEAN(?![A-Za-z])", "東協"),        # 中文旁邊沒有「單字邊界」，不能用 \b
]


def fix_pron(text, lang):
    for a, b in (PRON_ZH if lang == "zh" else PRON_EN):
        text = re.sub(a, b, text)
    return text


# ---------- 英文：Kokoro（另一個虛擬環境，用 kokoro_worker.py 常駐，一句一句交給它念）----------
_kokoro = None
_kokoro_failed = False


def kokoro_say(text, out_wav):
    global _kokoro, _kokoro_failed
    if _kokoro_failed:
        return False
    try:
        if _kokoro is None:
            if not os.path.exists(KOKORO_PY):
                raise RuntimeError("找不到 " + KOKORO_PY)
            worker = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kokoro_worker.py")
            _kokoro = subprocess.Popen([KOKORO_PY, worker, EN_VOICE, "1.0"], stdin=subprocess.PIPE,
                                       stdout=subprocess.PIPE, text=True, bufsize=1)
            hello = json.loads(_kokoro.stdout.readline() or "{}")
            if not hello.get("ready"):
                raise RuntimeError("kokoro 沒有啟動")
            log("loaded Kokoro", EN_VOICE)
        _kokoro.stdin.write(json.dumps({"text": text, "out": out_wav}) + "\n")
        _kokoro.stdin.flush()
        r = json.loads(_kokoro.stdout.readline() or "{}")
        if not r.get("ok"):
            raise RuntimeError(r.get("error") or "kokoro 沒有回應")
        return True
    except Exception as e:
        # Kokoro 出問題就整次改回 MeloTTS，語音照樣做得出來
        log("kokoro FAILED, back to MeloTTS:", repr(e)[:300])
        _kokoro_failed = True
        return False


# ---------- MeloTTS（中文；英文在 Kokoro 不能用時備用。第一次用才載入，載入要十幾秒）----------
_models = {}


def speak(text, lang, out_wav):
    text = fix_pron(text, lang)
    if lang == "en" and EN_ENGINE == "kokoro" and kokoro_say(text, out_wav):
        return
    if lang not in _models:
        from melo.api import TTS
        m = TTS(language="ZH" if lang == "zh" else "EN", device="cpu")
        ids = m.hps.data.spk2id                     # 不是一般的 dict，沒有 .get，要用 keys() 和 []
        names = list(ids.keys())
        want = "ZH" if lang == "zh" else EN_SPEAKER
        if want not in names:
            want = "EN-US" if "EN-US" in names else names[0]
        spk = ids[want]
        log("speaker", lang, want, "of", names)
        _models[lang] = (m, spk)
        log("loaded MeloTTS", lang)
    m, spk = _models[lang]
    m.tts_to_file(text, spk, out_wav, speed=1.0, quiet=True)


# ---------- 1. 新聞摘要語音 ----------
def do_tts(jobs, tried):
    done = []
    for j in jobs:
        if time_left() < 120:
            break
        k = j["key"]
        if k in tried or not j.get("text"):
            continue
        tried.add(k)
        try:
            w = os.path.join(TMP, "a.wav")
            mp = os.path.join(TMP, "a.mp3")
            speak(j["text"], j["lang"], w)
            to_mp3(w, mp)
            size = upload(mp, k)
            done.append({"id": j["id"], "lang": j["lang"], "key": k, "bytes": size, "chars": len(j["text"])})
            log("tts", k, size, "bytes")
        except Exception as e:
            log("tts FAILED", k, repr(e)[:300])
        if len(done) >= 10:                       # 每 10 則回報一次，萬一中途停掉也不會白做
            api_post("/audiojob/tts-done", {"items": done})
            done = []
    if done:
        api_post("/audiojob/tts-done", {"items": done})


# ---------- 2. 每日 Podcast：開場、國名、結尾現念，中間接上每則新聞的語音 ----------
def silence(path, sec):
    run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono", "-t", str(sec), "-c:a", "pcm_s16le", path])


def do_podcast(jobs, tried):
    gap = os.path.join(TMP, "gap.wav")
    if not os.path.exists(gap):
        silence(gap, 0.6)
    for j in jobs:
        if time_left() < 180:
            break
        k = j["key"]
        if k in tried:
            continue
        tried.add(k)
        try:
            parts = []
            for i, seg in enumerate(j["segments"]):
                w = os.path.join(TMP, "seg%03d.wav" % i)
                if seg.get("text"):
                    raw = os.path.join(TMP, "segraw.wav")
                    speak(seg["text"], j["lang"], raw)
                    to_wav(raw, w)
                else:
                    raw = os.path.join(TMP, "segraw.bin")
                    s3.download_file(BUCKET, seg["key"], raw)    # 可能還是舊的 WAV，也可能已經是 MP3，ffmpeg 都讀得懂
                    to_wav(raw, w)
                parts += [w, gap]
            lst = os.path.join(TMP, "list.txt")
            with open(lst, "w") as f:
                f.write("".join("file '%s'\n" % p for p in parts[:-1]))
            whole = os.path.join(TMP, "episode.wav")
            run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", whole])
            mp = os.path.join(TMP, "episode.mp3")
            to_mp3(whole, mp)
            sec = seconds(mp)
            size = upload(mp, k)
            api_post("/audiojob/podcast-done", {"day": j["day"], "lang": j["lang"], "key": k, "bytes": size,
                                                 "seconds": sec, "title": j["title"],
                                                 "items": add_trad(j["items"]) if j["lang"] == "zh" else j["items"]})
            log("podcast", k, "%.0fs" % sec, size, "bytes")
        except Exception as e:
            log("podcast FAILED", k, repr(e)[:300])


# ---------- 3. 把以前 Cloudflare 產生的 WAV（檔名是 .mp3）轉成真正的 MP3，空間省九成 ----------
def convert_old(limit):
    n = 0
    token = None
    while n < limit and time_left() > 120:
        kw = {"Bucket": BUCKET, "Prefix": "tts/", "MaxKeys": 1000}
        if token:
            kw["ContinuationToken"] = token
        page = s3.list_objects_v2(**kw)
        for o in page.get("Contents", []):
            if n >= limit or time_left() < 120:
                break
            k = o["Key"]
            if not k.endswith(".mp3"):
                continue
            head = s3.get_object(Bucket=BUCKET, Key=k, Range="bytes=0-3")["Body"].read()
            if head != b"RIFF":
                continue
            try:
                src = os.path.join(TMP, "old.wav")
                mp = os.path.join(TMP, "old.mp3")
                s3.download_file(BUCKET, k, src)
                to_mp3(src, mp)
                before = os.path.getsize(src)
                after = upload(mp, k)
                n += 1
                log("convert", k, before, "->", after)
            except Exception as e:
                log("convert FAILED", k, repr(e)[:300])
        if not page.get("IsTruncated"):
            break
        token = page.get("NextContinuationToken")
    log("converted", n, "old files")


def main():
    tried_tts, tried_pc = set(), set()
    # 先做新的語音，再做 Podcast（Podcast 要等當天每則都有語音）；做完一輪再問一次，直到沒事或時間到
    for _ in range(20):
        if time_left() < 180:
            break
        p = api_get("/audiojob/pending?limit=30")
        tts = [j for j in p.get("tts", []) if j["key"] not in tried_tts]
        if tts:
            do_tts(tts, tried_tts)
            continue
        pc = [j for j in p.get("podcast", []) if j["key"] not in tried_pc]
        if pc:
            do_podcast(pc, tried_pc)
            continue
        break
    fix_old_podcasts()
    convert_old(CONVERT_LIMIT)
    shutil.rmtree(TMP, ignore_errors=True)
    log("all done")


if __name__ == "__main__":
    main()
