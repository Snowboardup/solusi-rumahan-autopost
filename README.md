# Solusi Rumahan Autopost

Program ini menerbitkan konten Solusi Rumahan ke Facebook, Instagram, dan Threads lewat API resmi Meta. Programnya berjalan otomatis di GitHub Actions, jadi PC tidak perlu menyala.

| Jenis | Cara terbit |
|---|---|
| `fb_foto` | Dijadwalkan langsung di Facebook begitu jadwal masuk repo. Cerita FB (opsional) diterbitkan saat jamnya. |
| `ig_foto` | Diterbitkan tepat waktu lewat Instagram Content Publishing API. Gambar harus JPEG. |
| `reel` | IG Reels dan/atau FB Reels (`"target": ["ig", "fb"]`), diterbitkan tepat waktu. |
| `threads` | Satu postingan atau utas. Bagian berikutnya diterbitkan sebagai balasan ke bagian sebelumnya, dan link di bagian terakhir tampil sebagai kartu pratinjau. |

GitHub Actions berjalan tiap 10 menit, pukul 05:00–22:59 WIB. Jalannya bisa terlambat beberapa menit. Item yang terlambat lebih dari 3 jam tidak diterbitkan dan ditandai `terlewat`.

## Isi repo

- `jadwal/jadwal_mingguN.json`: daftar postingan per minggu. Formatnya ada di bawah.
- `docs/media/`: gambar dan video. Folder ini dipublikasikan lewat GitHub Pages karena Meta mengambil media dari link publik.
- `docs/index.html`: halaman link-in-bio, `docs/privacy.html`: kebijakan privasi aplikasi Meta.
- `status/status.json`: status tiap item (`menunggu`, `terjadwal_fb`, `terbit`, `terlewat`, `gagal`), ditulis otomatis.
- `state/`: token Threads yang terenkripsi. Token diperpanjang otomatis tiap 7 hari.

## Secrets (Settings > Secrets and variables > Actions)

Wajib diisi:

| Nama | Isi |
|---|---|
| `META_TOKEN` | Token system user Business Suite (tidak kedaluwarsa) dengan izin Halaman & Instagram |
| `THREADS_TOKEN` | Token Threads 60 hari dari "Generator Token Pengguna" di aplikasi Meta |
| `TOKEN_KEY` | Kalimat acak panjang buatanmu sendiri, untuk mengenkripsi token Threads yang diperpanjang otomatis |

Opsional, karena sudah dicari otomatis: `FB_PAGE_ID` (bawaan 1494008427124081), `IG_USER_ID` (diambil dari Halaman), `THREADS_USER_ID` (diambil dari token), `THREADS_APP_SECRET` (hanya untuk menukar token 1 jam).

Alamat media: `https://snowboardup.github.io/solusi-rumahan-autopost/media/...`. Halaman link-in-bio: https://snowboardup.github.io/solusi-rumahan-autopost/

## Menjalankan manual

Buka tab **Actions**, pilih **autopost**, klik **Run workflow**, lalu pilih salah satu perintah:

- `cek`: cek token, akun, file jadwal, dan link media, lalu tampilkan 10 item berikutnya
- `uji`: uji koneksi ke ketiga platform tanpa menerbitkan apa pun
- `dry`: simulasi tanpa menerbitkan
- `run`: terbitkan item yang sudah waktunya

## Format jadwal

```json
{
  "minggu": "Minggu 2",
  "items": [
    {"id": "2026-12-06_1130_fb_jemuran", "jenis": "fb_foto", "tanggal": "2026-12-06", "jam": "11:30",
     "gambar": "minggu2/2026-12-06_1130_fb.jpg", "caption": "... link: https://s.shopee.co.id/xxx", "story": true},
    {"id": "2026-12-06_1130_ig_jemuran", "jenis": "ig_foto", "tanggal": "2026-12-06", "jam": "11:30",
     "gambar": "minggu2/2026-12-06_1130_ig.jpg", "caption": "... link di bio"},
    {"id": "2026-12-08_2000_reel_payung", "jenis": "reel", "tanggal": "2026-12-08", "jam": "20:00",
     "video": "minggu2/2026-12-08_2000_payung.mp4", "target": ["ig", "fb"], "caption": "...",
     "caption_fb": "... link: https://s.shopee.co.id/xxx"},
    {"id": "2026-12-06_1145_th_jemuran", "jenis": "threads", "tanggal": "2026-12-06", "jam": "11:45",
     "gambar_threads": "minggu2/2026-12-06_1130_ig.jpg",
     "teks": ["hook (maks 500 byte)", "cerita/tips", "link: https://s.shopee.co.id/xxx"]}
  ]
}
```

Path media relatif terhadap `docs/media/`. Jam memakai WIB.

Facebook hanya bisa menjadwalkan postingan 10 menit sampai 30 hari ke depan. Jadwal yang lebih jauh akan didaftarkan ke Facebook otomatis begitu masuk rentang itu.
