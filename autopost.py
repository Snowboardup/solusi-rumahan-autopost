# -*- coding: utf-8 -*-
"""
Autopost Solusi Rumahan - menerbitkan konten lewat API resmi Meta.

Dijalankan oleh GitHub Actions (lihat .github/workflows/autopost.yml).

  fb_foto  : dijadwalkan langsung di Facebook (scheduled_publish_time), plus cerita opsional
  ig_foto  : diterbitkan tepat waktu lewat Instagram Content Publishing API
  reel     : IG Reels dan/atau FB Reels, diterbitkan tepat waktu
  threads  : satu postingan atau utas (bagian berikutnya = balasan ke bagian sebelumnya)

Perintah:
  python autopost.py run          proses semua item yang sudah waktunya (dipakai cron)
  python autopost.py dry          sama seperti run tapi tidak memanggil API yang menerbitkan
  python autopost.py cek          cek token, ID akun, media, dan daftar item berikutnya
  python autopost.py uji          uji koneksi tanpa menerbitkan apa pun
  python autopost.py validasi     cek format semua file jadwal
  python autopost.py threads-init simpan token Threads (dari secret) ke penyimpanan terenkripsi
"""
import base64
import datetime as dt
import glob
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import requests

BASE = Path(__file__).resolve().parent
JADWAL_DIR = BASE / "jadwal"
STATUS_FILE = BASE / "status" / "status.json"
STATE_DIR = BASE / "state"
MEDIA_DIR = BASE / "docs" / "media"

WIB = dt.timezone(dt.timedelta(hours=7))
GV = os.environ.get("GRAPH_VERSION", "v25.0")
GRAPH = f"https://graph.facebook.com/{GV}"
RUPLOAD = f"https://rupload.facebook.com/video-upload/{GV}"
THREADS = "https://graph.threads.net/v1.0"

TERLAMBAT_MAKS_MENIT = int(os.environ.get("TERLAMBAT_MAKS_MENIT", "180"))
FB_JADWAL_MIN_MENIT = 15          # Facebook: minimal 10 menit ke depan
FB_JADWAL_MAKS_HARI = 29          # Facebook: maksimal 30 hari ke depan

SELESAI = {"terbit", "terjadwal_fb", "terlewat", "dibatalkan"}

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


class ApiError(Exception):
    pass


def log(pesan):
    print(f"[{dt.datetime.now(WIB):%Y-%m-%d %H:%M:%S} WIB] {pesan}", flush=True)


def env(nama, wajib=True):
    v = os.environ.get(nama, "").strip()
    if wajib and not v:
        raise SystemExit(f"Secret/variable {nama} belum diisi di GitHub.")
    return v


# ======================================================================
# HTTP
# ======================================================================
SESI = requests.Session()


def _cek_respon(r, konteks):
    try:
        data = r.json()
    except ValueError:
        data = {"raw": r.text[:300]}
    if r.status_code >= 400 or (isinstance(data, dict) and "error" in data):
        err = data.get("error", data) if isinstance(data, dict) else data
        if isinstance(err, dict):
            msg = err.get("error_user_msg") or err.get("message") or str(err)
            kode = err.get("code")
            sub = err.get("error_subcode")
            raise ApiError(f"{konteks}: {msg} (kode {kode}/{sub}, HTTP {r.status_code})")
        raise ApiError(f"{konteks}: HTTP {r.status_code} {err}")
    return data


def http(method, url, konteks, params=None, data=None, headers=None, coba=3):
    terakhir = None
    for i in range(coba):
        try:
            r = SESI.request(method, url, params=params, data=data, headers=headers, timeout=120)
            if r.status_code >= 500:
                terakhir = ApiError(f"{konteks}: server {r.status_code}")
                time.sleep(5 * (i + 1))
                continue
            return _cek_respon(r, konteks)
        except requests.RequestException as e:
            terakhir = ApiError(f"{konteks}: koneksi gagal ({e.__class__.__name__})")
            time.sleep(5 * (i + 1))
    raise terakhir


# ======================================================================
# Token
# ======================================================================
_PAGE_TOKEN = None


def meta_token():
    return env("META_TOKEN")


_ID = {}


def ig_user_id():
    """ID akun IG: dari secret IG_USER_ID, atau dicari dari Halaman FB yang tertaut."""
    if "ig" not in _ID:
        v = env("IG_USER_ID", wajib=False)
        if not v:
            d = http("GET", f"{GRAPH}/{env('FB_PAGE_ID')}", "cari akun IG dari Halaman",
                     params={"fields": "instagram_business_account", "access_token": meta_token()})
            v = (d.get("instagram_business_account") or {}).get("id", "")
            if not v:
                raise ApiError("Halaman FB belum tertaut ke akun Instagram bisnis.")
        _ID["ig"] = v
    return _ID["ig"]


def threads_user_id():
    """ID Threads: dari secret THREADS_USER_ID, atau dicari dari token."""
    if "th" not in _ID:
        v = env("THREADS_USER_ID", wajib=False)
        if not v:
            v = http("GET", f"{THREADS}/me", "cari ID Threads",
                     params={"fields": "id", "access_token": threads_token()})["id"]
        _ID["th"] = v
    return _ID["th"]


def page_token():
    """Token Halaman FB dari token system user (tidak kedaluwarsa)."""
    global _PAGE_TOKEN
    if _PAGE_TOKEN is None:
        d = http("GET", f"{GRAPH}/{env('FB_PAGE_ID')}", "ambil token Halaman",
                 params={"fields": "access_token,name", "access_token": meta_token()})
        _PAGE_TOKEN = d.get("access_token") or meta_token()
    return _PAGE_TOKEN


def _fernet():
    from cryptography.fernet import Fernet
    kunci = env("TOKEN_KEY")
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(kunci.encode()).digest()))


def _hash(s):
    return hashlib.sha256(s.encode()).hexdigest()[:16]


def threads_simpan(token, sumber_hash):
    STATE_DIR.mkdir(exist_ok=True)
    (STATE_DIR / "threads_token.enc").write_bytes(_fernet().encrypt(token.encode()))
    meta = {"diperbarui": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "sumber": sumber_hash}
    (STATE_DIR / "threads_token.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")


def threads_token():
    """Token Threads: dari penyimpanan terenkripsi di repo; secret THREADS_TOKEN
    dipakai sebagai awal (atau kalau secret-nya diganti)."""
    rahasia = env("THREADS_TOKEN")
    enc = STATE_DIR / "threads_token.enc"
    meta_p = STATE_DIR / "threads_token.json"
    if enc.exists() and meta_p.exists():
        meta = json.loads(meta_p.read_text(encoding="utf-8"))
        if meta.get("sumber") == _hash(rahasia):
            return _fernet().decrypt(enc.read_bytes()).decode()
    return rahasia


def threads_init():
    """Simpan token dari secret. Token jangka pendek (1 jam) ditukar dulu ke 60 hari."""
    rahasia = env("THREADS_TOKEN")
    token = rahasia
    sekret = env("THREADS_APP_SECRET", wajib=False)
    if sekret:
        try:
            d = http("GET", "https://graph.threads.net/access_token", "tukar token Threads",
                     params={"grant_type": "th_exchange_token", "client_secret": sekret,
                             "access_token": rahasia})
            token = d["access_token"]
            log("Token Threads jangka pendek ditukar menjadi token 60 hari.")
        except ApiError as e:
            log(f"Token tidak perlu/tidak bisa ditukar ({e}); dipakai apa adanya.")
    threads_simpan(token, _hash(rahasia))
    log("Token Threads tersimpan terenkripsi.")


def threads_refresh_bila_perlu(dry=False):
    meta_p = STATE_DIR / "threads_token.json"
    if not os.environ.get("THREADS_TOKEN"):
        return False
    if not meta_p.exists():
        if dry:
            return False
        threads_init()
        return True
    meta = json.loads(meta_p.read_text(encoding="utf-8"))
    if meta.get("sumber") != _hash(env("THREADS_TOKEN")):
        if not dry:
            threads_init()
        return True
    umur = dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(meta["diperbarui"])
    if umur < dt.timedelta(days=7) or dry:
        return False
    d = http("GET", "https://graph.threads.net/refresh_access_token", "perpanjang token Threads",
             params={"grant_type": "th_refresh_token", "access_token": threads_token()})
    threads_simpan(d["access_token"], meta["sumber"])
    log("Token Threads diperpanjang 60 hari.")
    return True


# ======================================================================
# Jadwal & status
# ======================================================================
def waktu(item):
    return dt.datetime.strptime(f"{item['tanggal']} {item['jam']}", "%Y-%m-%d %H:%M").replace(tzinfo=WIB)


def muat_jadwal():
    items = []
    for p in sorted(glob.glob(str(JADWAL_DIR / "*.json"))):
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
        for it in data.get("items", []):
            it["_file"] = os.path.basename(p)
            items.append(it)
    items.sort(key=waktu)
    return items


def muat_status():
    if STATUS_FILE.exists():
        return json.loads(STATUS_FILE.read_text(encoding="utf-8"))
    return {}


def simpan_status(status, pesan_commit=None):
    STATUS_FILE.parent.mkdir(exist_ok=True)
    STATUS_FILE.write_text(json.dumps(status, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
    if pesan_commit and os.environ.get("GIT_AUTOCOMMIT") == "1":
        git_commit(pesan_commit)


def git_commit(pesan):
    """Simpan status ke repo segera, supaya item tidak diterbitkan dua kali."""
    try:
        subprocess.run(["git", "add", "status", "state"], cwd=BASE, check=True)
        r = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=BASE)
        if r.returncode == 0:
            return
        subprocess.run(["git", "commit", "-q", "-m", pesan], cwd=BASE, check=True)
        for _ in range(4):
            if subprocess.run(["git", "push", "-q"], cwd=BASE).returncode == 0:
                return
            subprocess.run(["git", "pull", "-q", "--rebase"], cwd=BASE)
        log("PERINGATAN: gagal push status ke repo.")
    except Exception as e:
        log(f"PERINGATAN: gagal commit status ({e}).")


def url_media(rel):
    base = env("MEDIA_BASE_URL").rstrip("/")
    return f"{base}/{rel.lstrip('/')}"


def path_media(rel):
    return MEDIA_DIR / rel


# ======================================================================
# Facebook
# ======================================================================
def fb_jadwalkan_foto(item, t, dry):
    """Jadwalkan foto di Facebook (Facebook sendiri yang menerbitkan pada jamnya)."""
    if dry:
        return {"dry": True}
    page = env("FB_PAGE_ID")
    jam = str(int(t.timestamp()))
    try:
        d = http("POST", f"{GRAPH}/{page}/photos", "jadwalkan foto FB",
                 data={"url": url_media(item["gambar"]), "caption": item["caption"],
                       "published": "false", "scheduled_publish_time": jam,
                       "unpublished_content_type": "SCHEDULED", "access_token": page_token()})
        return {"fb_photo_id": d.get("id"), "fb_post_id": d.get("post_id")}
    except ApiError as e:
        log(f"   cara 1 gagal ({e}); coba cara 2 (foto sementara + postingan terjadwal)")
    pid = http("POST", f"{GRAPH}/{page}/photos", "unggah foto sementara FB",
               data={"url": url_media(item["gambar"]), "published": "false", "temporary": "true",
                     "access_token": page_token()})["id"]
    d = http("POST", f"{GRAPH}/{page}/feed", "jadwalkan postingan FB",
             data={"message": item["caption"], "attached_media[0]": json.dumps({"media_fbid": pid}),
                   "published": "false", "scheduled_publish_time": jam,
                   "unpublished_content_type": "SCHEDULED", "access_token": page_token()})
    return {"fb_photo_id": pid, "fb_post_id": d.get("id")}


def fb_terbitkan_foto(item, dry):
    params = {"url": url_media(item["gambar"]), "caption": item["caption"],
              "published": "true", "access_token": page_token()}
    if dry:
        return {"dry": True}
    d = http("POST", f"{GRAPH}/{env('FB_PAGE_ID')}/photos", "terbitkan foto FB", data=params)
    return {"fb_photo_id": d.get("id"), "fb_post_id": d.get("post_id")}


def fb_cerita(item, dry):
    gambar = item.get("gambar_story") or item["gambar"]
    if dry:
        return {"dry": True}
    pid = http("POST", f"{GRAPH}/{env('FB_PAGE_ID')}/photos", "unggah foto cerita FB",
               data={"url": url_media(gambar), "published": "false", "access_token": page_token()})["id"]
    d = http("POST", f"{GRAPH}/{env('FB_PAGE_ID')}/photo_stories", "terbitkan cerita FB",
             data={"photo_id": pid, "access_token": page_token()})
    return {"fb_story_id": d.get("post_id")}


def fb_reel(item, dry):
    if dry:
        return {"dry": True}
    page = env("FB_PAGE_ID")
    tok = page_token()
    d = http("POST", f"{GRAPH}/{page}/video_reels", "mulai upload reel FB",
             data={"upload_phase": "start", "access_token": tok})
    vid = d["video_id"]
    http("POST", f"{RUPLOAD}/{vid}", "upload reel FB",
         headers={"Authorization": f"OAuth {tok}", "file_url": url_media(item["video"])})
    for _ in range(30):
        st = http("GET", f"{GRAPH}/{vid}", "status upload reel FB",
                  params={"fields": "status", "access_token": tok}).get("status", {})
        if st.get("uploading_phase", {}).get("status") == "complete" or st.get("video_status") in ("ready", "processing"):
            break
        time.sleep(10)
    http("POST", f"{GRAPH}/{page}/video_reels", "terbitkan reel FB",
         data={"upload_phase": "finish", "video_id": vid, "video_state": "PUBLISHED",
               "description": item.get("caption_fb") or item["caption"], "access_token": tok})
    return {"fb_reel_id": vid}


# ======================================================================
# Instagram
# ======================================================================
def ig_tunggu_container(cid, maks_detik):
    batas = time.time() + maks_detik
    while True:
        d = http("GET", f"{GRAPH}/{cid}", "status container IG",
                 params={"fields": "status_code,status", "access_token": meta_token()})
        kode = d.get("status_code")
        if kode == "FINISHED":
            return
        if kode in ("ERROR", "EXPIRED"):
            raise ApiError(f"Container IG {kode}: {d.get('status')}")
        if time.time() > batas:
            raise ApiError(f"Container IG belum siap setelah {maks_detik} detik (status {kode}).")
        time.sleep(8)


def ig_terbitkan(params, maks_detik, dry):
    if dry:
        return {"dry": True}
    ig = ig_user_id()
    params = dict(params, access_token=meta_token())
    cid = http("POST", f"{GRAPH}/{ig}/media", "buat container IG", data=params)["id"]
    ig_tunggu_container(cid, maks_detik)
    d = http("POST", f"{GRAPH}/{ig}/media_publish", "terbitkan IG",
             data={"creation_id": cid, "access_token": meta_token()})
    return {"ig_media_id": d.get("id")}


def ig_foto(item, dry):
    return ig_terbitkan({"image_url": url_media(item["gambar"]), "caption": item["caption"]}, 120, dry)


def ig_reel(item, dry):
    return ig_terbitkan({"media_type": "REELS", "video_url": url_media(item["video"]),
                         "caption": item.get("caption_ig") or item["caption"],
                         "share_to_feed": "true"}, 600, dry)


# ======================================================================
# Threads
# ======================================================================
def th_tunggu(cid, tok):
    for _ in range(18):
        d = http("GET", f"{THREADS}/{cid}", "status container Threads",
                 params={"fields": "status,error_message", "access_token": tok})
        s = d.get("status")
        if s == "FINISHED":
            return
        if s in ("ERROR", "EXPIRED"):
            raise ApiError(f"Container Threads {s}: {d.get('error_message')}")
        time.sleep(5)
    raise ApiError("Container Threads belum siap.")


def threads_utas(item, progres, dry, simpan):
    """Terbitkan utas. progres menyimpan bagian yang sudah terbit supaya
    kalau gagal di tengah, run berikutnya melanjutkan (bukan mengulang)."""
    bagian = item["teks"] if isinstance(item["teks"], list) else [item["teks"]]
    if dry:
        return {"dry": True, "bagian": len(bagian)}
    tok = threads_token()
    uid = threads_user_id()
    ids = list(progres.get("threads_ids", []))
    for i in range(len(ids), len(bagian)):
        data = {"text": bagian[i], "access_token": tok}
        if i == 0 and item.get("gambar_threads"):
            data.update(media_type="IMAGE", image_url=url_media(item["gambar_threads"]))
        else:
            data["media_type"] = "TEXT"
        if ids:
            data["reply_to_id"] = ids[-1]
        cid = http("POST", f"{THREADS}/{uid}/threads", f"buat Threads bagian {i + 1}", data=data)["id"]
        time.sleep(3)
        th_tunggu(cid, tok)
        pid = http("POST", f"{THREADS}/{uid}/threads_publish", f"terbitkan Threads bagian {i + 1}",
                   data={"creation_id": cid, "access_token": tok})["id"]
        ids.append(pid)
        progres["threads_ids"] = ids
        simpan()
    return {"threads_ids": ids}


# ======================================================================
# Proses utama
# ======================================================================
def proses(dry=False):
    status = muat_status()
    items = muat_jadwal()
    sekarang = dt.datetime.now(WIB)
    if not dry:
        try:
            if threads_refresh_bila_perlu():
                git_commit("token Threads diperbarui")
        except Exception as e:
            log(f"PERINGATAN token Threads: {e}")
    jumlah = 0
    for it in items:
        iid = it["id"]
        st = status.setdefault(iid, {"status": "menunggu"})
        t = waktu(it)
        jenis = it["jenis"]
        if st.get("status") in SELESAI and not (jenis == "fb_foto" and it.get("story") and st.get("story") == "menunggu"):
            continue
        selisih = (t - sekarang).total_seconds() / 60  # menit ke depan (negatif = sudah lewat)

        def simpan(pesan=None):
            simpan_status(status, pesan)

        try:
            if jenis == "fb_foto":
                if st.get("status") not in SELESAI:
                    if FB_JADWAL_MIN_MENIT <= selisih <= FB_JADWAL_MAKS_HARI * 1440:
                        log(f"FB foto {iid}: dijadwalkan di Facebook untuk {t:%d/%m %H:%M} WIB")
                        st.update(fb_jadwalkan_foto(it, t, dry), status="terjadwal_fb")
                    elif selisih < FB_JADWAL_MIN_MENIT and selisih > -TERLAMBAT_MAKS_MENIT:
                        log(f"FB foto {iid}: terlalu dekat untuk dijadwalkan, diterbitkan sekarang")
                        st.update(fb_terbitkan_foto(it, dry), status="terbit")
                    elif selisih <= -TERLAMBAT_MAKS_MENIT:
                        st.update(status="terlewat")
                    else:
                        continue  # lebih dari 29 hari lagi
                    if it.get("story"):
                        st.setdefault("story", "menunggu")
                    jumlah += 1
                    simpan(f"FB {iid}: {st['status']}")
                if it.get("story") and st.get("story") == "menunggu" and selisih <= 0:
                    if selisih > -TERLAMBAT_MAKS_MENIT:
                        log(f"Cerita FB {iid}")
                        st.update(fb_cerita(it, dry), story="terbit")
                    else:
                        st["story"] = "terlewat"
                    jumlah += 1
                    simpan(f"cerita FB {iid}")
                continue

            # jenis lain: diterbitkan tepat waktu
            if selisih > 0:
                continue
            if selisih <= -TERLAMBAT_MAKS_MENIT:
                log(f"{iid}: terlewat ({-selisih:.0f} menit), tidak diterbitkan")
                st.update(status="terlewat")
                simpan(f"{iid}: terlewat")
                continue
            if jenis == "ig_foto":
                log(f"IG foto {iid}")
                st.update(ig_foto(it, dry), status="terbit")
            elif jenis == "reel":
                target = it.get("target", ["ig"])
                if "ig" in target and not st.get("ig_media_id"):
                    log(f"IG reel {iid}")
                    st.update(ig_reel(it, dry))
                    simpan(f"IG reel {iid}")
                if "fb" in target and not st.get("fb_reel_id"):
                    log(f"FB reel {iid}")
                    st.update(fb_reel(it, dry))
                st["status"] = "terbit"
            elif jenis == "threads":
                log(f"Threads {iid}")
                st.update(threads_utas(it, st, dry, lambda: simpan_status(status, f"Threads {iid} (sebagian)")),
                          status="terbit")
            else:
                st.update(status="dibatalkan", pesan=f"jenis tidak dikenal: {jenis}")
            st["waktu_terbit"] = dt.datetime.now(WIB).isoformat(timespec="seconds")
            st.pop("pesan", None)
            jumlah += 1
            simpan(f"{jenis} {iid}: {st['status']}")
        except ApiError as e:
            st["percobaan"] = st.get("percobaan", 0) + 1
            st["pesan"] = str(e)[:400]
            log(f"GAGAL {iid}: {e}")
            if st["percobaan"] >= 5:
                st["status"] = "gagal"
            simpan(f"{iid}: gagal ({st['percobaan']})")
    if dry:
        log(f"[DRY] {jumlah} item akan diproses. Status tidak disimpan.")
    else:
        simpan_status(status)
        log(f"Selesai. {jumlah} item diproses.")
    gagal = [k for k, v in status.items() if v.get("status") == "gagal"]
    if gagal:
        log(f"Item gagal permanen: {', '.join(gagal)}")
        return 1
    return 0


# ======================================================================
# Validasi, cek, uji
# ======================================================================
def validasi(cek_url=False):
    masalah = []
    ids = set()
    for it in muat_jadwal():
        iid = it.get("id", "?")
        if iid in ids:
            masalah.append(f"{iid}: id dobel")
        ids.add(iid)
        try:
            waktu(it)
        except Exception:
            masalah.append(f"{iid}: tanggal/jam salah (YYYY-MM-DD, HH:MM)")
        j = it.get("jenis")
        if j not in ("fb_foto", "ig_foto", "reel", "threads"):
            masalah.append(f"{iid}: jenis '{j}' tidak dikenal")
            continue
        media = []
        if j in ("fb_foto", "ig_foto"):
            media.append(it.get("gambar"))
        if j == "fb_foto" and it.get("gambar_story"):
            media.append(it["gambar_story"])
        if j == "reel":
            media.append(it.get("video"))
        if j == "threads" and it.get("gambar_threads"):
            media.append(it["gambar_threads"])
        for m in media:
            if not m:
                masalah.append(f"{iid}: file media belum diisi")
            elif not path_media(m).exists():
                masalah.append(f"{iid}: file tidak ada: docs/media/{m}")
            elif j in ("ig_foto",) and not m.lower().endswith((".jpg", ".jpeg")):
                masalah.append(f"{iid}: gambar Instagram harus JPEG")
        if j in ("fb_foto", "ig_foto", "reel"):
            cap = it.get("caption", "")
            if not cap:
                masalah.append(f"{iid}: caption kosong")
            if len(cap) > 2200:
                masalah.append(f"{iid}: caption lebih dari 2.200 karakter")
            if len(re.findall(r"#\w+", cap)) > 30:
                masalah.append(f"{iid}: lebih dari 30 hashtag")
        if j == "threads":
            bagian = it.get("teks") if isinstance(it.get("teks"), list) else [it.get("teks") or ""]
            for i, b in enumerate(bagian, 1):
                if not b:
                    masalah.append(f"{iid}: bagian {i} kosong")
                if len(b.encode("utf-8")) > 500:
                    masalah.append(f"{iid}: bagian {i} lebih dari 500 byte ({len(b.encode('utf-8'))})")
        if cek_url and os.environ.get("MEDIA_BASE_URL"):
            for m in media:
                if m:
                    try:
                        r = SESI.head(url_media(m), timeout=30, allow_redirects=True)
                        if r.status_code != 200:
                            masalah.append(f"{iid}: media belum bisa diakses publik ({r.status_code}): {url_media(m)}")
                    except requests.RequestException:
                        masalah.append(f"{iid}: media tidak bisa diakses: {url_media(m)}")
    return masalah


def cek():
    ok = True

    def baris(nama, hasil, ket=""):
        nonlocal ok
        ok = ok and hasil
        log(f"  {'OK   ' if hasil else 'GAGAL'} {nama} {ket}")

    log("Cek secret & akun:")
    for n in ("META_TOKEN", "FB_PAGE_ID", "THREADS_TOKEN", "TOKEN_KEY", "MEDIA_BASE_URL"):
        baris(f"secret {n}", bool(os.environ.get(n)))
    try:
        d = http("GET", f"{GRAPH}/{env('FB_PAGE_ID')}", "Halaman FB",
                 params={"fields": "name", "access_token": page_token()})
        baris("Halaman Facebook", True, d.get("name", ""))
    except (Exception, SystemExit) as e:
        baris("Halaman Facebook", False, str(e))
    try:
        d = http("GET", f"{GRAPH}/{ig_user_id()}", "akun IG",
                 params={"fields": "username", "access_token": meta_token()})
        baris("Instagram", True, "@" + d.get("username", "") + f" (id {ig_user_id()})")
        d = http("GET", f"{GRAPH}/{ig_user_id()}/content_publishing_limit", "kuota IG",
                 params={"fields": "quota_usage,config", "access_token": meta_token()})
        baris("kuota posting IG", True, json.dumps(d.get("data", [{}])[0]))
    except (Exception, SystemExit) as e:
        baris("Instagram", False, str(e))
    try:
        d = http("GET", f"{THREADS}/me", "akun Threads",
                 params={"fields": "id,username", "access_token": threads_token()})
        baris("Threads", True, "@" + d.get("username", "") + f" (id {d.get('id')})")
    except (Exception, SystemExit) as e:
        baris("Threads", False, str(e))

    log("Cek file jadwal & media:")
    m = validasi(cek_url=True)
    for x in m:
        baris("jadwal", False, x)
    if not m:
        baris("jadwal & media", True)

    log("10 item berikutnya:")
    status = muat_status()
    sekarang = dt.datetime.now(WIB)
    n = 0
    for it in muat_jadwal():
        if waktu(it) < sekarang - dt.timedelta(hours=3):
            continue
        log(f"  {waktu(it):%a %d/%m %H:%M}  {it['jenis']:<8} {it['id']:<40} {status.get(it['id'], {}).get('status', 'menunggu')}")
        n += 1
        if n >= 10:
            break
    return 0 if ok else 1


def uji():
    """Uji koneksi tanpa menerbitkan: container IG & Threads dibuat tapi tidak diterbitkan
    (kedaluwarsa sendiri dalam 24 jam), foto FB diunggah tidak terbit lalu dihapus."""
    contoh = next((it for it in muat_jadwal() if it["jenis"] in ("ig_foto", "fb_foto")), None)
    if not contoh:
        raise SystemExit("Belum ada item foto di jadwal untuk diuji.")
    url = url_media(contoh["gambar"])
    log(f"Media uji: {url}")
    hasil = 0
    try:
        pid = http("POST", f"{GRAPH}/{env('FB_PAGE_ID')}/photos", "uji FB",
                   data={"url": url, "published": "false", "temporary": "true",
                         "access_token": page_token()})["id"]
        log(f"  OK    FB: foto tidak terbit berhasil diunggah (id {pid})")
        try:
            http("DELETE", f"{GRAPH}/{pid}", "hapus foto uji", params={"access_token": page_token()})
            log("        foto uji dihapus lagi")
        except ApiError:
            pass
    except Exception as e:
        hasil = 1
        log(f"  GAGAL FB: {e}")
    if contoh["gambar"].lower().endswith((".jpg", ".jpeg")):
        try:
            cid = http("POST", f"{GRAPH}/{ig_user_id()}/media", "uji IG",
                       data={"image_url": url, "caption": "uji", "access_token": meta_token()})["id"]
            ig_tunggu_container(cid, 120)
            log(f"  OK    IG: container siap (tidak diterbitkan, id {cid})")
        except Exception as e:
            hasil = 1
            log(f"  GAGAL IG: {e}")
    try:
        tok = threads_token()
        cid = http("POST", f"{THREADS}/{threads_user_id()}/threads", "uji Threads",
                   data={"media_type": "TEXT", "text": "uji koneksi", "access_token": tok})["id"]
        th_tunggu(cid, tok)
        log(f"  OK    Threads: container siap (tidak diterbitkan, id {cid})")
    except Exception as e:
        hasil = 1
        log(f"  GAGAL Threads: {e}")
    return hasil


def main():
    perintah = sys.argv[1] if len(sys.argv) > 1 else "run"
    if perintah == "run":
        return proses(dry=False)
    if perintah == "dry":
        return proses(dry=True)
    if perintah == "cek":
        return cek()
    if perintah == "uji":
        return uji()
    if perintah == "validasi":
        m = validasi()
        for x in m:
            print("-", x)
        print("OK" if not m else f"{len(m)} masalah")
        return 1 if m else 0
    if perintah == "threads-init":
        threads_init()
        git_commit("simpan token Threads")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
