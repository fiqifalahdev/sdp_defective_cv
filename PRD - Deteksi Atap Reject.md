# PRD --- Sistem Inspeksi Cacat Permukaan Atap UPVC

**Versi:** 0.1\
**Status:** Draft awal\
**Tanggal:** 5 November 2026\
**Produk:** Sistem inspeksi visual produksi atap UPVC\
**Arsitektur:** Backend API terpisah dari Computer Vision Service

------------------------------------------------------------------------

## 1. Ringkasan Produk

Sistem ini membantu proses inspeksi visual produk atap UPVC untuk
mengidentifikasi cacat permukaan, khususnya area cekung atau lubang
akibat proses pendinginan plastik yang tidak merata.

Sistem terdiri dari tiga bagian utama:

1.  **Frontend Dashboard** --- antarmuka operator/supervisor untuk
    melihat kamera, status inspeksi, hasil deteksi, dan dataset.
2.  **Backend API** --- pusat pengelolaan data, konfigurasi kamera,
    pengguna, sesi inspeksi, hasil inspeksi, dan komunikasi dengan
    frontend.
3.  **Computer Vision Service** --- service Python mandiri yang
    menangani koneksi kamera, pengambilan frame, penyimpanan gambar,
    preprocessing, dan integrasi model deteksi pada tahap berikutnya.

Backend dan Computer Vision Service harus menjadi aplikasi/service
terpisah. Backend tidak melakukan pemrosesan frame video secara
langsung.

## 2. Latar Belakang dan Masalah

Pemeriksaan permukaan produk saat ini berpotensi masih bergantung pada
pengamatan operator. Cacat berupa cekungan/lubang dapat terlewat,
terutama jika ukuran cacat kecil, pencahayaan berubah, atau kecepatan
produksi tinggi.

Sistem akan dikembangkan bertahap. Tahap awal berfokus pada konektivitas
kamera dan pengumpulan dataset yang representatif. Model AI tidak
dianggap siap produksi sebelum diuji menggunakan data produksi yang
terpisah dari data training.

## 3. Tujuan

-   Menghubungkan kamera EZVIZ H3c ke PC inspeksi melalui jaringan
    lokal.
-   Menyediakan live view dan pengambilan gambar dari kamera.
-   Menyimpan sampel produk normal dan NG secara terstruktur.
-   Menyediakan API agar dashboard frontend tidak mengakses database
    atau file service secara langsung.
-   Menyimpan metadata sesi inspeksi, gambar, status perangkat, dan
    hasil deteksi.
-   Menyiapkan arsitektur agar model YOLO atau Anomalib dapat
    ditambahkan tanpa mengubah kontrak API utama.
-   Menyediakan dasar evaluasi performa model sebelum digunakan sebagai
    alat bantu keputusan produksi.

## 4. Batasan dan Ruang Lingkup

### 4.1 In Scope --- MVP

-   Registrasi dan konfigurasi kamera.
-   Status koneksi kamera dan status Computer Vision Service.
-   Live view melalui mekanisme yang aman dan sesuai kemampuan
    kamera/service.
-   Capture gambar manual.
-   Klasifikasi dataset manual: `normal` dan `ng`.
-   Metadata gambar: waktu, kamera, sesi, label, operator, dan lokasi
    file.
-   Dashboard API untuk daftar kamera, sesi capture, dataset, dan
    ringkasan statistik.
-   Logging, health check, dan konfigurasi service.
-   Pengujian di area produksi secara terbatas.

### 4.2 Out of Scope --- MVP

-   Kontrol otomatis mesin produksi atau conveyor.
-   Penolakan produk otomatis (reject mechanism).
-   Penentuan kualitas produk secara final tanpa validasi operator.
-   Multi-camera synchronization.
-   Training model langsung dari dashboard.
-   Integrasi PLC/SCADA.
-   Analitik prediktif proses produksi.
-   Klaim akurasi model sebelum tersedia dataset uji yang representatif.

### 4.3 Tahap Lanjutan

-   Inference model YOLO/Anomalib.
-   Deteksi dan lokalisasi area cacat.
-   Riwayat hasil inspeksi dan tren NG.
-   Notifikasi jika tingkat NG melewati ambang batas.
-   Integrasi dengan PLC atau sistem produksi setelah feasibility study.
-   Multi-line dan multi-camera.

## 5. Pengguna dan Hak Akses

  -----------------------------------------------------------------------
  Role                                Hak akses utama
  ----------------------------------- -----------------------------------
  Admin                               Mengelola pengguna, kamera,
                                      konfigurasi, dan seluruh data

  Supervisor                          Melihat dashboard, sesi inspeksi,
                                      dataset, dan hasil

  Operator                            Melihat kamera dan membuat
                                      capture/label sesuai izin

  Engineer                            Melihat status service, dataset,
                                      log teknis, dan hasil evaluasi
                                      model
  -----------------------------------------------------------------------

Untuk MVP, role dapat disederhanakan menjadi Admin, Supervisor, dan
Operator. Hak akses harus divalidasi oleh Backend API, bukan hanya
disembunyikan di frontend.

## 6. Rekomendasi Arsitektur

``` text
                    +-------------------------+
                    |     Frontend Dashboard  |
                    |  Web UI / React / Vue   |
                    +------------+------------+
                                 |
                           HTTPS / REST
                                 |
                    +------------v------------+
                    |       Backend API       |
                    |       NestJS / Node     |
                    |                         |
                    | Auth & RBAC             |
                    | Camera Registry         |
                    | Capture Sessions        |
                    | Dataset Metadata        |
                    | Inspection Results      |
                    | Dashboard Aggregation  |
                    +------+-------------+----+
                           |             |
                    SQL    |             | Internal API
                           |             |
                 +---------v--+    +-----v----------------+
                 | PostgreSQL |    | Computer Vision     |
                 |            |    | Service             |
                 | Metadata   |    | Python + FastAPI    |
                 +------------+    | OpenCV / RTSP       |
                                   | Capture / Inference |
                                   +-----+---------------+
                                         |
                                      RTSP/LAN
                                         |
                                   +-----v-----+
                                   | EZVIZ H3c |
                                   +-----------+

                 Image storage:
                 Local disk / NAS initially
                 S3-compatible object storage later
```

### 6.1 Tanggung Jawab Backend API

Backend menjadi **system of record** untuk data aplikasi dan dashboard.

-   Autentikasi dan otorisasi pengguna.
-   CRUD kamera dan konfigurasi non-rahasia.
-   Registrasi Computer Vision Service dan status heartbeat.
-   Membuat serta mengelola capture session.
-   Meminta CV Service memulai/menghentikan capture.
-   Menyimpan metadata file dan label dataset.
-   Menyediakan daftar gambar dan statistik untuk dashboard.
-   Menyimpan hasil inference dan versi model.
-   Audit log untuk tindakan penting.

Backend tidak boleh menerima atau memproses setiap frame video sebagai
request REST biasa. Video/frame berukuran besar ditangani oleh CV
Service dan media disimpan pada storage.

### 6.2 Tanggung Jawab Computer Vision Service

CV Service adalah service Python yang berdiri sendiri.

-   Mengelola koneksi ke kamera melalui RTSP.
-   Memeriksa status stream dan reconnect jika koneksi terputus.
-   Mengambil frame dan menyediakan preview.
-   Menyimpan gambar hasil capture.
-   Mengirim metadata capture ke Backend API.
-   Menjalankan preprocessing.
-   Menjalankan inference model pada tahap lanjutan.
-   Mengirim heartbeat dan status teknis ke Backend API.
-   Menyediakan endpoint health dan status internal.

CV Service tidak mengelola akun pengguna atau menjadi sumber utama data
bisnis.

### 6.3 Komunikasi Antarservice

-   Frontend hanya berkomunikasi dengan Backend API.
-   Backend berkomunikasi dengan CV Service melalui internal REST API.
-   CV Service mengirim event/metadata capture ke Backend melalui
    internal API.
-   Kredensial service-to-service menggunakan API key atau mekanisme
    token internal.
-   Endpoint internal CV Service tidak diekspos langsung ke internet.
-   Jika diperlukan, gunakan message broker pada tahap berikutnya; tidak
    wajib untuk MVP.

### 6.4 Live View

Jangan mengirim setiap frame melalui endpoint JSON Backend.

Pilihan implementasi: 1. MVP: preview melalui endpoint streaming yang
disediakan CV Service dan diproksikan oleh reverse proxy/gateway. 2.
Alternatif: WebSocket atau WebRTC jika diperlukan latensi rendah dan
banyak client. 3. RTSP hanya digunakan di jaringan internal antara
kamera dan CV Service; browser umumnya tidak memutar RTSP secara native.

Untuk satu kamera dan satu dashboard lokal, mulai dari solusi paling
sederhana. Evaluasi beban CPU, bandwidth, dan jumlah viewer sebelum
memilih WebRTC.

## 7. Rekomendasi Teknologi

  -----------------------------------------------------------------------
  Komponen                Rekomendasi             Alasan
  ----------------------- ----------------------- -----------------------
  Frontend                React atau Vue +        Dashboard web
                          TypeScript              

  Backend API             NestJS + TypeScript     Modular, terstruktur,
                                                  Swagger/OpenAPI

  Database                PostgreSQL              Metadata, relasi, dan
                                                  query dashboard

  ORM                     Prisma                  Akses database
                                                  terstruktur

  CV Service              Python + FastAPI        Service Python mandiri

  Video/frame             OpenCV                  Capture dan pengolahan
                                                  frame

  Model AI                YOLO atau Anomalib      Dipilih setelah dataset
                                                  dan karakter cacat
                                                  dievaluasi

  Image storage           Folder lokal/NAS pada   Sederhana untuk satu PC
                          MVP                     inspeksi

  Deployment              Docker Compose          Menjalankan API,
                                                  database, dan CV
                                                  Service

  API documentation       Swagger/OpenAPI         Kontrak API untuk
                                                  frontend dan integrasi
  -----------------------------------------------------------------------

**Catatan keputusan:** PostgreSQL adalah rekomendasi awal, bukan
keharusan. Jika infrastruktur perusahaan sudah menetapkan database lain,
keputusan dapat disesuaikan sebelum implementasi.

## 8. Struktur Repository

Direkomendasikan menggunakan satu repository dengan folder service
terpisah (monorepo sederhana). Ini memudahkan koordinasi awal, tetapi
setiap service tetap memiliki dependency, Dockerfile, konfigurasi, dan
proses deploy sendiri.

``` text
upvc-inspection/
├── README.md
├── PRD.md
├── .gitignore
├── .env.example
├── docker-compose.yml
│
├── backend/
│   ├── Dockerfile
│   ├── package.json
│   ├── prisma/
│   │   ├── schema.prisma
│   │   └── migrations/
│   ├── src/
│   │   ├── main.ts
│   │   ├── app.module.ts
│   │   ├── config/
│   │   ├── common/
│   │   │   ├── decorators/
│   │   │   ├── guards/
│   │   │   ├── filters/
│   │   │   ├── interceptors/
│   │   │   └── utils/
│   │   ├── modules/
│   │   │   ├── auth/
│   │   │   ├── users/
│   │   │   ├── cameras/
│   │   │   ├── cv-services/
│   │   │   ├── capture-sessions/
│   │   │   ├── dataset/
│   │   │   ├── inspections/
│   │   │   ├── dashboard/
│   │   │   └── audit-logs/
│   │   └── health/
│   └── test/
│
├── cv-service/
│   ├── Dockerfile
│   ├── requirements.txt
│   ├── app/
│   │   ├── main.py
│   │   ├── api/
│   │   │   ├── routes/
│   │   │   │   ├── health.py
│   │   │   │   ├── cameras.py
│   │   │   │   ├── streams.py
│   │   │   │   └── captures.py
│   │   ├── core/
│   │   │   ├── config.py
│   │   │   └── logging.py
│   │   ├── services/
│   │   │   ├── camera_manager.py
│   │   │   ├── rtsp_client.py
│   │   │   ├── frame_capture.py
│   │   │   ├── image_storage.py
│   │   │   ├── preprocessing.py
│   │   │   └── inference_service.py
│   │   ├── schemas/
│   │   └── workers/
│   └── tests/
│
├── frontend/
│   └── (aplikasi dashboard)
│
├── storage/
│   ├── dataset/
│   │   ├── normal/
│   │   └── ng/
│   └── captures/
│
└── docs/
    ├── architecture.md
    ├── api-contract.md
    └── deployment.md
```

Folder `storage/` adalah lokasi mount volume saat deployment, bukan
tempat menyimpan file gambar ke Git. Pada deployment Docker, gunakan
volume persisten atau NAS.

## 9. Modul Backend

### 9.1 Auth & Users

-   Login/logout.
-   JWT access token.
-   Role-based access control.
-   Pengelolaan akun pengguna.
-   Password disimpan dalam bentuk hash.

### 9.2 Cameras

-   Registrasi kamera.
-   Nama, model, lokasi/line produksi.
-   IP/hostname dan status konfigurasi koneksi.
-   Status online/offline dan waktu pemeriksaan terakhir.
-   Pengaturan stream disimpan secara aman.

Jangan mengirim RTSP URL lengkap beserta password ke frontend. Backend
menyimpan secret secara aman dan hanya mengirim informasi kamera yang
aman untuk ditampilkan.

### 9.3 CV Services

-   Registrasi instance CV Service.
-   Status online/offline.
-   Versi aplikasi dan waktu heartbeat terakhir.
-   Status kamera/stream yang dilaporkan CV Service.
-   Informasi error terakhir yang aman ditampilkan.

### 9.4 Capture Sessions

-   Membuat sesi capture.
-   Memilih kamera dan kategori/produk.
-   Memulai dan menghentikan capture.
-   Mencatat operator dan waktu.
-   Ringkasan jumlah gambar normal dan NG.

### 9.5 Dataset

-   Daftar gambar.
-   Filter berdasarkan label, kamera, sesi, dan waktu.
-   Mengubah label gambar dengan audit trail.
-   Menghapus/arsip gambar sesuai hak akses.
-   Metadata ukuran, resolusi, format, dan lokasi file.

### 9.6 Inspections

Modul ini disiapkan sejak awal, tetapi inference dapat dinonaktifkan
sampai model tersedia.

-   Menyimpan hasil inference.
-   Label hasil: normal, NG, atau uncertain.
-   Confidence score.
-   Bounding box/mask jika model mendukung.
-   Model name dan model version.
-   Waktu proses dan referensi gambar.

## 10. Rancangan Data Awal

  -----------------------------------------------------------------------
  Entitas                             Kolom utama
  ----------------------------------- -----------------------------------
  users                               id, name, username, password_hash,
                                      role, is_active

  cameras                             id, name, model, location,
                                      ip_address,
                                      stream_config_secret_ref, is_active

  cv_services                         id, name, host, version, status,
                                      last_heartbeat_at

  capture_sessions                    id, camera_id, operator_id, status,
                                      started_at, ended_at

  dataset_images                      id, camera_id, session_id,
                                      file_path, label, captured_at,
                                      width, height, file_size

  inspections                         id, image_id, model_version,
                                      result, confidence,
                                      processing_time_ms

  audit_logs                          id, user_id, action, entity_type,
                                      entity_id, created_at
  -----------------------------------------------------------------------

Gunakan UUID untuk ID jika tidak ada kebutuhan integrasi yang
mengharuskan format lain. Simpan file gambar di file storage, bukan
sebagai BLOB database. Database hanya menyimpan metadata dan referensi
file.

**Catatan label:** `normal` dan `ng` adalah label awal. Tambahkan
`uncertain` untuk sampel yang belum bisa dipastikan. Untuk anotasi
bounding box/segmentation, simpan anotasi dalam format terpisah atau
tabel khusus, jangan hanya mengandalkan label tingkat gambar.

## 11. Rancangan API Backend

Base path: `/api/v1`

  Method   Endpoint                        Fungsi
  -------- ------------------------------- --------------------------
  POST     `/auth/login`                   Login
  GET      `/users/me`                     Profil pengguna aktif
  GET      `/cameras`                      Daftar kamera
  POST     `/cameras`                      Registrasi kamera
  GET      `/cameras/:id`                  Detail kamera
  PATCH    `/cameras/:id`                  Ubah konfigurasi kamera
  GET      `/cameras/:id/status`           Status kamera/stream
  GET      `/cv-services`                  Status CV Service
  POST     `/capture-sessions`             Membuat sesi capture
  POST     `/capture-sessions/:id/start`   Memulai capture
  POST     `/capture-sessions/:id/stop`    Menghentikan capture
  GET      `/capture-sessions`             Daftar sesi
  GET      `/dataset/images`               Daftar gambar dan filter
  GET      `/dataset/images/:id`           Metadata gambar
  PATCH    `/dataset/images/:id/label`     Mengubah label
  GET      `/dashboard/summary`            Ringkasan dashboard
  GET      `/inspections`                  Riwayat hasil inspeksi

Endpoint internal untuk CV Service menggunakan autentikasi
service-to-service:

  ---------------------------------------------------------------------------------
  Method                  Endpoint internal                 Fungsi
  ----------------------- --------------------------------- -----------------------
  POST                    `/internal/cv/heartbeat`          Heartbeat service

  POST                    `/internal/captures/events`       Menerima metadata
                                                            capture

  POST                    `/internal/inspections/results`   Menerima hasil
                                                            inference

  GET                     `/internal/cameras/:id/config`    Mengambil konfigurasi
                                                            kamera yang diizinkan
  ---------------------------------------------------------------------------------

Endpoint internal harus dipisahkan dari API publik dan dibatasi melalui
jaringan internal, token service, atau keduanya.

### 11.1 Contoh Respons Daftar Kamera

``` json
{
  "data": [
    {
      "id": "camera-uuid",
      "name": "Kamera Inspeksi Line 1",
      "model": "EZVIZ H3c",
      "ipAddress": "192.168.0.86",
      "connectionStatus": "online",
      "streamStatus": "unknown",
      "lastSeenAt": "2026-11-05T09:00:00+07:00"
    }
  ]
}
```

Status `online` berarti perangkat dapat dijangkau sesuai pemeriksaan
konektivitas. Status `streamStatus` harus diverifikasi terpisah melalui
CV Service.

### 11.2 Contoh Membuat Capture Session

Request:

``` json
{
  "cameraId": "camera-uuid",
  "productCode": "UPVC-ROOF-001",
  "notes": "Pengambilan sampel awal shift pagi"
}
```

Response:

``` json
{
  "data": {
    "id": "session-uuid",
    "status": "created",
    "cameraId": "camera-uuid",
    "startedAt": null
  }
}
```

### 11.3 Standar API

-   Gunakan format response yang konsisten.
-   Gunakan HTTP status code sesuai kondisi.
-   Validasi input pada Backend.
-   Dokumentasikan API menggunakan Swagger.
-   Gunakan pagination dan filter untuk dataset.
-   Gunakan ISO 8601 untuk timestamp.
-   Jangan mengembalikan password, verification code, atau RTSP
    credential.
-   Berikan error code yang stabil agar frontend dapat menangani error.

## 12. Alur Capture Gambar

1.  Operator login ke dashboard.
2.  Operator memilih kamera.
3.  Frontend meminta Backend membuat capture session.
4.  Backend memeriksa izin dan status CV Service.
5.  Backend meminta CV Service memulai sesi.
6.  CV Service membuka RTSP stream.
7.  Operator melihat preview.
8.  Operator mengambil gambar.
9.  CV Service menyimpan file ke storage.
10. CV Service mengirim metadata gambar ke Backend.
11. Backend menyimpan metadata dan label awal.
12. Frontend mengambil daftar gambar melalui Backend API.

Jika penyimpanan file gagal, CV Service harus melaporkan kegagalan dan
tidak mengirim event sukses. Gunakan ID capture yang unik agar retry
tidak membuat metadata duplikat.

## 13. Persyaratan Fungsional

  ID      Persyaratan                                        Prioritas
  ------- -------------------------------------------------- -----------
  FR-01   Admin dapat mengelola kamera                       Must
  FR-02   Sistem menampilkan status konektivitas kamera      Must
  FR-03   CV Service dapat membuka RTSP stream               Must
  FR-04   Operator dapat membuat capture session             Must
  FR-05   Operator dapat mengambil dan menyimpan frame       Must
  FR-06   Gambar memiliki label normal/NG/uncertain          Must
  FR-07   Dashboard dapat melihat daftar dan detail gambar   Must
  FR-08   Dashboard menampilkan ringkasan jumlah sampel      Should
  FR-09   Sistem menyimpan audit perubahan label             Should
  FR-10   Sistem menyimpan hasil inference dan versi model   Later
  FR-11   Sistem mendukung lebih dari satu kamera            Later

## 14. Persyaratan Non-Fungsional

-   Backend dan CV Service dapat dijalankan, dihentikan, dan diperbarui
    secara terpisah.
-   Kegagalan CV Service tidak boleh membuat Backend API ikut berhenti.
-   CV Service memiliki mekanisme reconnect dan timeout.
-   File gambar tidak hilang ketika container direstart.
-   API menggunakan autentikasi dan otorisasi.
-   Credential kamera tidak ditampilkan di dashboard atau log.
-   Semua service menyediakan health check.
-   Log memiliki timestamp dan correlation/request ID.
-   Pengambilan frame tidak boleh menyebabkan memory terus meningkat.
-   Resolusi, FPS, dan interval capture dapat dikonfigurasi.
-   Sistem harus dapat berjalan di jaringan lokal pabrik tanpa
    ketergantungan cloud untuk fungsi inti.

Target performa numerik (FPS, waktu respons, jumlah viewer, kapasitas
storage) ditetapkan setelah pengujian kamera, PC, resolusi, dan kondisi
jaringan aktual.

## 15. Keamanan dan Operasional

-   Jangan commit `.env`, password kamera, token, atau verification code
    ke Git.
-   Simpan RTSP credential di environment/secret store.
-   Batasi akses port RTSP dan endpoint internal pada LAN yang
    diperlukan.
-   Gunakan HTTPS untuk akses dashboard jika melewati jaringan yang
    tidak sepenuhnya tepercaya.
-   Batasi tipe dan ukuran file upload.
-   Validasi path file untuk mencegah path traversal.
-   Terapkan backup database dan image storage.
-   Terapkan retensi dataset dan prosedur penghapusan.
-   Sinkronkan waktu PC/service menggunakan NTP.
-   Pisahkan konfigurasi development, staging, dan production.

## 16. Strategi Dataset dan AI

### 16.1 Pengumpulan Data

Kumpulkan gambar dari variasi kondisi nyata: - Produk normal dan NG. -
Posisi dan jarak kamera yang konsisten. - Variasi pencahayaan dan shift
produksi. - Variasi warna, ukuran, dan tipe produk jika ada. - Cacat
kecil dan besar. - Kondisi permukaan yang sulit dibedakan dari
bayangan/refleksi.

Hindari mengambil banyak frame berurutan dari satu produk lalu membagi
frame tersebut secara acak ke train dan test. Hal itu dapat menyebabkan
data leakage dan membuat evaluasi terlihat lebih baik dari kondisi
sebenarnya.

### 16.2 Label dan Anotasi

-   Label awal tingkat gambar: `normal`, `ng`, `uncertain`.
-   Jika targetnya menemukan lokasi cekungan, buat bounding box atau
    segmentation mask.
-   Definisikan panduan anotasi agar beberapa annotator memberi label
    secara konsisten.
-   Simpan identitas annotator, waktu anotasi, dan versi guideline.

### 16.3 Pemilihan Model

-   YOLO: cocok jika tersedia anotasi lokasi cacat berupa bounding box
    atau segmentation.
-   Anomalib: layak dievaluasi jika sampel cacat sulit dikumpulkan dan
    pendekatan anomaly detection lebih sesuai.
-   Pilih model berdasarkan hasil eksperimen pada test set yang mewakili
    produksi, bukan hanya kemudahan implementasi.

### 16.4 Metrik Evaluasi

-   Precision dan recall untuk kelas NG.
-   False negative rate: cacat yang terlewat.
-   False positive rate: produk normal yang salah ditandai.
-   mAP jika menggunakan object detection.
-   Inference latency dan throughput.
-   Evaluasi per tipe produk, kondisi pencahayaan, dan ukuran cacat.

Untuk inspeksi kualitas, false negative perlu mendapat perhatian khusus.
Keputusan ambang confidence harus disepakati bersama tim
produksi/quality control.

## 17. Tahapan Implementasi

### Phase 0 --- Validasi Perangkat dan Jaringan

-   [x] Kamera mendapat IP lokal `192.168.0.86`.
-   [x] PC berhasil ping kamera.
-   [x] TCP port 554 dapat diakses.
-   [ ] Validasi RTSP stream benar-benar tampil.
-   [ ] Catat resolusi, FPS, dan stabilitas stream.
-   [ ] Pastikan sudut kamera dan pencahayaan sesuai inspeksi.

Catatan: hasil ping dan port 554 yang terbuka belum membuktikan stream
RTSP berhasil dibaca.

### Phase 1 --- Fondasi Service

-   [ ] Buat repository dan struktur folder.
-   [ ] Buat Backend NestJS dan Swagger.
-   [ ] Buat database dan migration.
-   [ ] Buat CV Service FastAPI.
-   [ ] Buat health check kedua service.
-   [ ] Implementasi komunikasi internal Backend ↔ CV Service.
-   [ ] Buat konfigurasi environment dan Docker Compose.

### Phase 2 --- Camera dan Capture

-   [ ] Registrasi kamera melalui Backend.
-   [ ] CV Service membaca konfigurasi kamera.
-   [ ] Implementasi RTSP reconnect dan status stream.
-   [ ] Implementasi live preview.
-   [ ] Implementasi capture manual.
-   [ ] Simpan file dan metadata.
-   [ ] Uji alur capture dari dashboard sampai storage.

### Phase 3 --- Dataset Management

-   [ ] Daftar gambar dan filter.
-   [ ] Label normal/NG/uncertain.
-   [ ] Koreksi label dan audit trail.
-   [ ] Export dataset untuk labeling/training.
-   [ ] Buat dokumentasi guideline dataset.

### Phase 4 --- Model AI

-   [ ] Siapkan dataset train/validation/test.
-   [ ] Buat baseline YOLO dan/atau Anomalib.
-   [ ] Evaluasi false negative dan false positive.
-   [ ] Simpan model version dan hasil evaluasi.
-   [ ] Integrasikan inference ke CV Service.
-   [ ] Tampilkan hasil inference di dashboard.

### Phase 5 --- Pilot Produksi

-   [ ] Uji pada area produksi terbatas.
-   [ ] Bandingkan hasil sistem dengan inspeksi manual.
-   [ ] Catat kasus salah deteksi.
-   [ ] Evaluasi performa pada jam/shift berbeda.
-   [ ] Dapatkan persetujuan Quality Control sebelum penggunaan
    operasional.

## 18. Kriteria Penerimaan MVP

MVP dianggap selesai jika:

1.  Dashboard dapat login sesuai role.
2.  Admin dapat mendaftarkan kamera.
3.  Backend menampilkan status CV Service.
4.  CV Service berhasil membuka stream kamera.
5.  Operator dapat memulai dan mengakhiri sesi capture.
6.  Operator dapat menyimpan gambar normal, NG, atau uncertain.
7.  Gambar tersimpan secara persisten dan metadata tercatat di database.
8.  Dashboard dapat menampilkan daftar dan detail gambar.
9.  Backend dan CV Service dapat direstart secara independen.
10. Credential kamera tidak terekspos ke frontend.
11. Kegagalan kamera/storage menghasilkan status error yang dapat
    ditelusuri.

## 19. Risiko dan Mitigasi

  -----------------------------------------------------------------------
  Risiko                              Mitigasi
  ----------------------------------- -----------------------------------
  RTSP tidak stabil                   Reconnect, timeout, heartbeat, dan
                                      log

  Kamera tidak mendukung fitur        Validasi model/firmware dan uji
  tertentu                            protokol

  Cacat sulit terlihat                Evaluasi posisi kamera, lensa,
                                      pencahayaan, dan sudut

  Dataset tidak representatif         Ambil sampel lintas produk, shift,
                                      dan kondisi

  Label tidak konsisten               Guideline anotasi dan review sampel

  False negative tinggi               Prioritaskan recall NG dan evaluasi
                                      threshold

  Storage cepat penuh                 Retensi, monitoring kapasitas, dan
                                      NAS

  CV Service berhenti                 Restart policy dan health
                                      monitoring

  Dashboard membebani kamera          Batasi viewer/FPS dan gunakan satu
                                      capture pipeline
  -----------------------------------------------------------------------

## 20. Keputusan yang Masih Perlu Dikonfirmasi

1.  **Kamera:** apakah satu EZVIZ H3c digunakan untuk pilot, atau akan
    ada beberapa kamera?
2.  **PC inspeksi:** spesifikasi CPU, RAM, GPU, OS, dan lokasi
    penyimpanan.
3.  **Database:** apakah PostgreSQL dapat digunakan atau perusahaan
    memiliki database standar?
4.  **Frontend:** React atau Vue, atau sudah ada dashboard yang akan
    digunakan?
5.  **Penyimpanan:** disk lokal PC, NAS, atau object storage?
6.  **Pengambilan gambar:** manual oleh operator terlebih dahulu atau
    otomatis berdasarkan interval/trigger?
7.  **Inspeksi:** apakah kamera melihat produk diam atau produk bergerak
    di conveyor?
8.  **Kebutuhan live view:** berapa pengguna dashboard yang perlu
    melihat stream secara bersamaan?

------------------------------------------------------------------------

## 21. Rekomendasi Keputusan Teknis Awal

Untuk menghindari kompleksitas berlebihan, implementasi awal disarankan:

-   **Backend:** NestJS modular monolith.
-   **CV Service:** FastAPI + OpenCV, satu proses capture pipeline per
    kamera.
-   **Database:** PostgreSQL.
-   **Storage:** folder lokal/NAS dengan metadata di PostgreSQL.
-   **Integrasi:** REST internal antara Backend dan CV Service.
-   **Deployment:** Docker Compose pada PC/server lokal.
-   **Frontend:** mengakses Backend API; media preview menggunakan jalur
    streaming yang disediakan CV Service/reverse proxy.
-   **AI:** belum diwajibkan pada MVP; prioritaskan kualitas dataset dan
    kestabilan capture.

Dengan pendekatan ini, penambahan model AI nantinya cukup dilakukan di
CV Service. Backend dan frontend tetap menggunakan kontrak API yang
stabil.
