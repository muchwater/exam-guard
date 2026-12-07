# 보드 자원 사용량과 end-to-end 지연 (2026-12-06~)

## 요약
- 시험 한 교시 동안 보드가 버티는지 봤다. CPU, 메모리, 온도, 클럭(thermal throttling)을 1초 간격으로 잰다.

| 조건 | 길이 | CPU 전체 평균 | SoC 온도 평균 / 최대 | throttling | 비고 |
|---|---|---|---|---|---|
| (a) 대기 | 80분 | 0.9% | 46.1 / 63.0 °C | 없음 | 최대값은 OS apt 작업 |
| (b) network만 | 67.7분 | 1.5% | 47.2 / 58.3 °C | 없음 | 52분에 온도 정체. 전원 분리로 중단 |
| (c) vision만 | 15분 | 25.6% | 66.5 / 73.5 °C | 없음 | 15분 안에 정체 안 됨(+1.5 °C) |
| (d) network + vision | — | — | — | — | 못 잼(아래 "(d)") |

- **(c) vision만:** demo.live가 core 1.24개를 쓴다. `vision.total`은 평균 40 ms이고 15분 동안 늘지 않았다.
- **2절:**
  - B2 시도 20회 중 12회를 감지했고, 신호 밖 감지는 206초 동안 2건이었다.
  - 카메라 지연은 참고값 약 0.17–0.21초다. 300프레임을 채우지 못해 5프레임 값이다.
  - alert 지연은 구성 요소의 실측값으로 계산하면 약 0.17–0.38초다.
- **장소가 다르다:** (a)(b)는 2026-12-06 양재 건물에서, (c)와 2절은 2026-12-07 KAIST에서 쟀다. 실내 온도가 다르므로 온도는 조건끼리 직접 비교하지 않는다.
- **길이가 다르다:** 사용자 요청(2026-12-07, 전체 검증을 1시간 안에)으로 (c)를 15분으로 줄였다. 80분 값은 아직 측정하지 않았다(TBD).
- **전력은 보드에서 읽을 수 없다.** 외부 USB-C PD 측정기가 필요하다(아래 "전력").

## 1. 자원 사용량

### 조건
| 조건 | 보드에서 도는 것 | 실행 |
|---|---|---|
| (a) 대기 | OS만. exam-guard 프로세스 없음. 동글은 managed, wlan0은 AP에 붙어 있음 | `bash tools/resource_session.sh a <이름> 4800` |
| (b) network만 | `demo.live --monitor --no-video` + 시험용 업로드 서버 | `bash tools/resource_session.sh b <이름> 4800 configs/site_spark3.yaml` |
| (c) vision만 | `demo.live --no-net` + 카메라 + B2 규칙 | `bash tools/resource_session.sh c <이름> 4800 - configs/camera_imx708_1080p.yaml` |
| (d) network + vision | (b) + 카메라 + B2 규칙 | `bash tools/resource_session.sh d <이름> 4800 configs/site_spark3.yaml configs/camera_imx708_1080p.yaml` |

- **길이 80분(4800 s):** 수능 1교시(국어) 시험 시간이다(한국교육과정평가원). 그보다 먼저 온도가 정체되면 그 시각도 함께 보고한다(아래 "온도 정체").
- **고정한 것:**
  - 카메라: RUBIK Pi 3 CSI 카메라(Camera Module 3, IMX708), 1920×1080, 14.37 fps(`configs/camera_imx708_1080p.yaml`).
    - 처음 지시는 1080p 30 fps였다. 이 보드의 IMX708 드라이버는 1080p에서 14/1까지만 받는다(15/1, 30/1 거부, 2026-12-07 확인).
    - 사용자와 14 fps로 정했다(2026-12-07). B2는 1.0초 이상 이어지는 동작이고, 규칙은 10 Hz 자세로 맞췄다. vision 처리도 약 21 fps라 30 fps를 다 쓰지 못한다.
    - `frc-mode=capture-request`로 센서 속도(14.37 fps)를 그대로 받는다. 기본값(frame-skip)은 약 2.9초마다 한 프레임을 버려 139 ms 간격을 만든다. 그러면 B2의 `max_gap_s`(113 ms)를 넘어 B2 상태가 끊긴다.
  - AP 채널 10.
  - 업로드 계획 `calib` seed 7을 6번 이어 붙인 것. 보정에 쓰지 않은 seed다.
  - B2 설정 `configs/b2_derived.yaml`.
  - 같은 코드 커밋. `meta.json`의 `commit`에 남는다.
- **업로더는 보드가 아니라 spark3의 무선이다.** 배포에서는 수험생 기기가 올리므로, 보드는 감지만 해야 한다. 보드가 직접 올리면 JPEG 인코딩과 송신이 보드 부하에 섞인다.
  - spark3에서는 `tools/remote_uploads.sh`가 내보낸 계획을 실행한다. 계획: `python -m tools.ota_session --plan calib --seed 7 --repeat 6 --export <dir>`.
  - 시험용 업로드 서버(`capture.upload_server`, `http.server`)는 보드 유선 포트의 netns에서 돈다. 배포에는 없는 부하이므로 프로세스별 표에 따로 적는다.
- 웹 화면(`--web 127.0.0.1:8765`)은 (b)–(d)에서 켜 둔다. 접속자는 없다. 카메라가 있으면 화면용 JPEG을 초당 몇 장씩 인코딩한다(`demo/web.py` `JPEG_FPS`).
- 측정 중에는 보드에 새 ssh 접속을 하지 않는다.
  - 접속할 때마다 사용자 세션(systemd --user, pipewire)이 새로 떠서 CPU를 몇 초 쓴다(2026-12-06 확인).
  - 그래서 ssh 세션 하나를 측정 내내 열어 둔다. 모든 조건이 같다.

### 지표 (`tools/resource_monitor.py`, 1초 간격)
| 지표 | 출처 | 비고 |
|---|---|---|
| core별·전체 CPU 사용률 | `/proc/stat` | busy = 전체 − idle − iowait |
| 프로세스 CPU·RSS | `/proc/<pid>/stat` | 인자 하나가 패턴과 같은 프로세스를 묶는다(`demo.live`, `tcpdump` 등). 100% = core 하나 |
| 메모리 | `/proc/meminfo` | MemTotal − MemAvailable |
| SoC 온도 | `/sys/class/thermal/thermal_zone*` | `soc_temp_c` = cpu0–11·cpuss0–1 센서의 최댓값. 다른 센서(GPU, NPU, DDR 등)도 모두 기록 |
| CPU 클럭 | `cpufreq/scaling_cur_freq` | core별 |
| throttling | `cooling_device*/cur_state`, `scaling_max_freq` | 아래 |

- **throttling 판정:** 셋 중 하나라도 나타나면 throttling이다.
  - `cpufreq-cpu0/4/7` cooling device가 0보다 크다. thermal framework가 클러스터 최대 클럭을 낮춘 것이다.
  - `scaling_max_freq`가 `cpuinfo_max_freq`보다 낮다.
  - `cdsp_sw`(NPU)가 0보다 크다.
- CPU 센서의 trip point는 110 / 118 / 125 °C다(보드 `trip_point_*_temp`).
- 측정 도구 자체도 core 하나의 약 4%를 쓴다. 모든 조건에 똑같이 들어가고, `procs.csv`의 `monitor`로 남는다.
- **온도 정체:** 60초 이동평균에 1차 계단 응답 T(t) = T∞ − (T∞ − T0)·e^(−t/τ)를 맞춘다.
  - 95%에 이르는 시간 t95 = 3τ를 정체 시각으로 본다(1차계 settling time의 표준 정의).
  - 맞춘 상승폭이 센서 분해능보다 작으면 "상승 없음"으로 적는다.
- 결과물:
  - 원자료: `data/runs/<이름>/res/{system.csv, procs.csv, meta.json}`
  - 요약: `python -m tools.resource_monitor summarize <run>/res ... --out <json>`. 조건별 평균, p95, 최대를 낸다.
  - 시간 추이: (b)·(d)에서는 `--live <run>`을 주면 5분 구간별로 낸다.
    - `vision.total`: `latency.csv`. 이제 행마다 시각이 있고, 메모리에 쌓지 않고 바로 파일에 쓴다.
    - network 판정 지연: `net_detect.csv`.

### 전력
- 보드에서 소프트웨어로 읽을 수 있는 입력 전력 센서는 없다. 2026-12-06에 확인했다.

| 위치 | 보이는 것 | 판단 |
|---|---|---|
| `/sys/class/power_supply/qcom-battmgr-dcin` | 종류 Mains, `present`/`status`만 있음. 전압·전류 항목 없음 | 읽을 값 없음 |
| `qcom-battmgr-usb` (`hwmon34`) | `online=0`, 전류 0. 전압이 0과 68,028(단위 mV면 68 V)을 오감 | 전원 경로가 아님. 값이 물리적으로 맞지 않음 |
| `qcom-battmgr-wls` (`hwmon35`) | 무선 충전, `online=0`. 전류가 165–475 mA를 오감 | 부하를 따라가지 않음(아래) |
| `ucsi-source-psy` (`hwmon37`) | `online=0`, 0 | 읽을 값 없음 |
| `hwmon0–32` | 온도 센서만 | — |

- 부하 시험(8 core를 12초 동안 바쁘게 돌림): 무선 충전 전류는 대기 190–360 mA, 부하 180–475 mA, 직후 165–175 mA였다. 부하와 상관이 없었다.
- 그래서 전력은 추정하지 않는다. **외부 USB-C PD 측정기(전압·전류 로깅)를 보드 전원 입력에 끼워야 한다.**

### 결과
원자료는 `data/measured/resource/<조건>/{system.csv.gz, procs.csv.gz, meta.json, os_jobs.json}`에 있다. 요약은 `data/measured/resource_use.json`이고, 그림은 `fig14_resource_timeline.png`(결과 묶음)다.

| 지표 (평균 / p95 / 최대) | (a) 대기 | (b) network만 | (c) vision만 |
|---|---|---|---|
| CPU 전체 (%) | 0.90 / 1.39 / 16.4 | 1.48 / 2.13 / 12.9 | 25.6 / 26.4 / 32.8 |
| CPU 전체, OS 작업 구간 제외 (%) | 0.82 / 1.25 / 8.8 | 1.47 / 2.01 / 12.9 | 25.6 / 26.4 / 32.8 |
| 가장 바쁜 core (%) | core 1: 4.2 / 5.9 / 24.8 | core 0: 3.6 / 7.2 / 30.1 | core 7: 53.0 / 64.1 / 79.6 |
| 메모리 사용 (MB) | 705 / 710 / 808 | 786 / 789 / 797 | 1618 / 1657 / 1699 |
| SoC 온도 (°C) | 46.1 / 46.5 / 63.0 | 47.2 / 47.7 / 58.3 | 66.5 / 70.0 / 73.5 |
| demo.live CPU (%, core 1개 = 100) | — | 3.0 / 4.0 / 62 | 124 / 128 / 133 |
| demo.live RSS (MB) | — | 128 / 129 | 254 / 263 |
| `vision.total` (ms) | — | — | 40.1 / 45.6 / 60.5 |

#### (a) 대기 (2026-12-06 05:26:57–06:46:57 UTC, 양재)
- core 1이 다른 core보다 높은 것은 측정 도구가 주로 이 core에서 돌기 때문이다(도구 자체 4.1%).
- throttling은 없었다. cooling device가 내내 0이었고 `scaling_max_freq`도 내내 최대였다.
- 온도는 오르지 않았다. 처음 5분 46.3 °C에서 마지막 5분 45.5 °C로 내려갔고, 실내 온도 변화로 본다.
- 최대값 두 번은 OS 예약 작업이다(`os_jobs.json`, 보드 journal).
  - 15분: `apt-daily.service`, CPU 16.7 s. core 7이 약 20초 동안 100%, SoC 63.0 °C까지 올랐다.
  - 34분: `apt-daily-upgrade.service`, CPU 6.6 s.
  - 시험 중에도 돌 수 있다. 배포에서는 시험 시간 동안 이 타이머를 끄는 것을 검토한다.
- 메모리 사용은 시간당 10.6 MB 늘었다. demo.live는 없는 상태다.

#### (b) network만 (2026-12-06 07:00–08:08 UTC, 양재)
- spark3 무선에서 업로드 120회를 계획했다. 처음 100회가 성공한 뒤, 이동하느라 보드 전원을 뺐다(67.7분).
  - 전원이 끊기면서 측정 파일 끝 2.4 kB가 NUL로 남았다. 그 부분은 잘라 냈다(`*.csv.raw`는 로컬에만 있다).
  - 업로드 판정 지연 파일(`net_detect.csv`)은 종료 시점에 쓰도록 되어 있어서 남지 않았다.
- **온도는 52분에 정체됐다**(t95 = 3τ). 80분 시험 동안 47 °C 근처에서 머문다고 본다.
- demo.live는 CPU 3.0%(core 1개 기준), RSS 128 MB였다. 68분 동안 3 MB 늘었다.
- 업로드 판정 지연은 같은 구성의 다른 라이브 실측으로 대신한다.
  - `live_hd4`: 20건, 중앙값 171 ms, 최대 181 ms.
  - 스모크: 5건, 중앙값 175 ms.

#### (c) vision만 (2026-12-07 07:36–07:51 UTC, KAIST, 15분)
- 카메라는 IMX708, 1920×1080, 14.37 fps다. B2 규칙과 좌석 설정 `configs/seat_kaist_desk.yaml`을 썼다.
- 팀원이 자리를 떠서 화면에 사람이 거의 없었다. 사람이 있을 때(`res_qr_trials`, 7분)와 비교하면 다음과 같다.
  - `vision.total` 평균: 사람 없음 40.1 ms, 사람 있음 39.9 ms.
  - CPU 전체 평균: 25.6% 대 26.2%. demo.live: 124% 대 123%.
  - 장면에 따른 차이는 작다.
- demo.live CPU 124%(core 1.24개)는 다음으로 이루어진다.
  - 프레임 읽기와 색 변환(CPU `videoconvert`).
  - 전처리.
  - 영상 저장(mp4v).
  - 웹 화면 JPEG.
  - 자세 추론 자체는 NPU에서 돈다.
- 가장 바쁜 core 7(53%)은 큰 core다(policy7, 최대 2707 MHz).
- **온도:** 평균 66.5 °C, 최대 73.5 °C였다. throttling은 없었다. 첫 trip point는 110 °C다.
  - 시작할 때 이미 53 °C였다. 직전에 QR 분석으로 CPU를 썼기 때문이다.
  - 15분 안에 정체되지 않았다(+1.5 °C, 거의 직선).
  - 이 기울기를 그대로 늘리면 80분에 약 +8 °C(평균 75 °C 근처)다. 선형 외삽일 뿐이고 측정값이 아니다. 80분 측정은 TBD로 남긴다.
- 시스템 메모리는 대기보다 약 900 MB 많고, 시간당 105 MB 늘었다.
  - demo.live RSS는 254 MB로 평탄했다(254.1 → 254.6 MB).
  - 그러니 늘어난 것은 demo.live 밖이다(카메라 서비스, 페이지 캐시 등). 80분에 그만큼 늘어도 약 140 MB이고, 전체(MemTotal 약 7.3 GB) 중 여유가 크다.

#### (d) network + vision: 못 잼
- 2026-12-07 KAIST에서 MacBook(아이폰 핫스팟, 2.4 GHz 6번 채널, 802.11ax)을 업로더로 15분 시도했다.
- 동글은 그 업로드를 판정하지 못했다.
  - MacBook 주소가 든 프레임 15.8만 개 중 BlockAck가 0개였다. 나머지는 RTS/CTS와 ACK였다.
  - 우리 방식은 BlockAck로 업로드를 복원한다(`capture/ba_recon.py`, 동글은 LDPC 때문에 데이터 프레임을 못 읽는다). BlockAck가 없으면 판정할 수 없다.
- RTS 개수와 RTS Duration도 업로드와 배경이 겹쳐서 판정에 쓸 수 없었다.
  - 업로드 1건당 1 ms가 넘는 RTS: 중앙값 15개, 적게는 1개.
  - 업로드가 없는 2초 구간: 많게는 34개.
- 업로드가 802.11ax의 trigger 기반 상향 전송으로 나가고 BlockAck도 HE 형식이라, 802.11n 칩이 받지 못하는 것으로 본다(추정).
- 양재 건물 AP에서는 BlockAck가 legacy 속도로 오가서 판정됐다(라이브 24/24, spark3 19/19).
- (d)를 재려면 BlockAck를 legacy/HT로 보내는 2.4 GHz AP가 필요하다(양재 AP나 802.11n 공유기).
- 그 15분 실행은 카메라 변환이 깨진 상태였다(아래 "카메라"). 그래서 자원 수치도 쓰지 않는다.

## 2. 카메라를 붙인 뒤: end-to-end 지연 (2026-12-07, KAIST)

### 카메라 설정에서 확인한 것
- **센서:** RUBIK Pi 3 CSI 커넥터에 Camera Module 3(IMX708)을 꽂았다. 보드 매뉴얼상 22핀 0.5 mm 커넥터다.
  - 지금 케이블은 래치가 닫히지 않는다. 손으로 눌렀을 때 센서가 잡혔고(`Probe success ... sensor_id:0x708`), 지금은 래치가 살짝 걸린 상태다.
  - 매뉴얼이 확인한 케이블은 Pi 5용 Standard–Mini(22핀↔15핀)다.
- **프레임률:** 이 드라이버는 1080p에서 14/1까지만 받는다. 실제 센서는 14.37 fps(간격 69.6 ms)로 찍는다.
  - 기본값 `frc-mode=frame-skip`은 14 fps에 맞추려고 약 2.9초마다 한 장을 버린다. 그러면 139 ms 간격이 생겨 B2의 `max_gap_s`(113 ms)를 넘는다.
  - `frc-mode=capture-request`로 그 문제를 없앴다. 5분 연속으로 4310프레임을 받았고, 간격 최대 88 ms, 읽기 실패 0이었다.
- **색 변환:** 하드웨어 `qtivtransform`의 BGR 출력은 OpenCV가 잘못 읽었다(장면이 가로로 3번 반복).
  - CPU `videoconvert`로 바꿨다(`configs/camera_imx708_1080p.yaml`).
  - 이 문제를 프레임을 직접 보기 전까지 몰랐다. 그 전의 카메라 실행(`res_d_trials`, 06:29 UTC의 자세 확인)은 쓰지 않는다. `res_c_trials`부터는 고친 설정이다.
- **stdout:** Qualcomm 카메라 소스는 해제될 때 fd 1(stdout)을 닫는다. 그래서 `LiveCamera.close()`가 stdout/stderr를 보존했다가 되돌린다.

### 카메라 지연 (`tools/camera_latency.py`, `tools/qr_offset_fix.py`): 참고값만
- MacBook 브라우저에 QR 시계(`tools/trial_server.py` `/clock`)를 띄우고 카메라로 136초를 찍었다.
  - QR에는 보드 시각이 들어 있다. 페이지가 `/time` 왕복으로 시계 차이를 쟀다. 왕복 시간은 52–115 ms였다.
- **1951프레임 중 5프레임만 읽혔다.**
  - 페이지가 화면 주사율(60 Hz)마다 QR을 새로 그렸다. 카메라 노출이 그보다 길어서 QR 여러 장이 한 프레임에 겹쳤다.
- 읽힌 프레임의 지연(프레임 timestamp − 화면 시각)은 다음과 같다. 300프레임 기준에 못 미친다.

| 보정 | 프레임 | 중앙값 | 범위 |
|---|---|---|---|
| 그릴 때 쓴 시계 차이 그대로 | 5 | 174 ms | 166–206 ms |
| 왕복이 가장 짧은 시계 차이 하나로 다시 맞춤 | 4 | 200 ms | 169–209 ms |

- 시계 차이 오차는 ±26 ms(왕복 52 ms의 절반)다. 화면 지연(한 refresh 16.7 ms와 패널 응답)도 들어 있어서 상한 쪽 값이다.
- 다시 잴 때는 QR을 노출보다 길게(예: 0.2초) 유지하게 하고, 그만큼의 위상 차를 분석에서 다룬다. 화면을 카메라 앞에 30초 두면 된다.
- 그래서 `vision.camera.pipeline_delay_s`는 아직 TBD다.

### B2 시도 20회 (`tools/trial_server.py` `/trials`, `data/measured/trials_20261207/`)
- 팀원이 카메라 앞에서 했다. 신호는 3초이고("안경 누르기!"), 10초마다 한 번이다. 시작 전 카운트다운은 3초다.
- 정답은 신호 구간이다(보드 시각). 반응 시간은 빼지 않았다.

| 실행 | 안내 | 감지 | 신호 밖 감지 (시도 구간 안) |
|---|---|---|---|
| `res_c_trials` | 안내 없음 | 7/20 | 2 (207초) |
| `res_qr_trials` | "1–2초 잡고 있기", 사이에는 손을 책상에 | **12/20** | **2 (206초)** |

- 감지된 B2 event의 길이는 1.0–1.5초다. 규칙의 최소 길이(1.0초)를 겨우 넘는다. 놓친 8회는 누른 시간이 짧았거나, 낮은 카메라 각도에서 손목·코 거리 조건을 넘지 못한 것으로 본다.
  - 카메라가 책상 높이에서 올려다본다. 규칙은 정면 카메라 녹화로 맞춘 것이다(`docs/b2_dataset.md`).
- 판정 지연(B2 event가 알려진 시각 − 감지된 동작 끝)은 12건에서 중앙값 163 ms, p90 173 ms, 최대 174 ms였다.
  - 내용은 `max_gap_s`(113 ms) + 한 프레임(70 ms) 안팎이다. 동작이 끝난 뒤 끊김이 113 ms 넘게 이어져야 event가 닫히기 때문이다.

### Alert 지연: 구성 요소 실측값으로 계산
- B2와 업로드를 함께 하는 시험은 업로드 판정이 되는 AP가 없어 하지 못했다((d) 참조). 그래서 각 경로를 따로 잰 값으로 계산한다. 측정값이 아니라 계산값이다.
  - **B2 경로:** 실제 동작 끝 → B2 event = 카메라 지연(약 0.17–0.21초, 참고값) + 판정 지연(0.163초, 최대 0.174초) ≈ **0.33–0.38초**.
  - **업로드 경로:** 업로드 끝 → 업로드 event = 0.171초(중앙값, 20건), 최대 0.181초(`live_hd4`).
- fusion은 두 event 중 늦게 들어온 쪽이 판정되는 순간 alert을 낸다(`fusion/time_window.py`). 그래서 alert 지연(alert 시각 − 두 event 중 늦게 끝난 쪽의 끝)은 다음과 같다.
  - B2와 업로드가 같이 끝나면 B2 경로가 더 길어서 **약 0.33–0.38초**다.
  - 업로드가 B2보다 0.2초 넘게 늦게 끝나면(사진을 찍고 올리는 보통의 경우) 업로드 경로대로 **약 0.17–0.18초**다.

### fusion 시간창 (`fusion.pre_s`, `fusion.post_s`): TBD 유지
- **`pre_s`:** 카메라와 스니퍼의 timestamp 차이를 덮어야 한다.
  - 둘 다 보드 시계라 시계 차이는 없다. 남는 것은 카메라 지연(0.17–0.21초, 참고값)과 B2 시작 경계 오차(한 프레임 70 ms)다.
  - 그래서 `pre_s` ≥ 약 0.28초가 된다. 카메라 지연이 5프레임 참고값이라 config에는 넣지 않았다.
- **`post_s`:** 촬영 동작이 끝난 뒤 업로드가 시작되기까지의 시간이다. 실제 부정행위 기기(폰이나 안경 카메라)의 "촬영 → 업로드 시작" 시간에서 정해야 한다.
  - 이번 시험은 신호와 동시에 업로드해서 이 값을 주지 않는다.
- 시험에서만 쓴 임시 값은 `configs/fusion_trial_window.yaml`(3초)이다. alert 시각에는 영향이 없다.
