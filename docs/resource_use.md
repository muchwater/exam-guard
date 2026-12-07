# 보드 자원 사용량과 end-to-end 지연 (2026-12-06~)

## 요약
- 시험 한 교시 동안 보드가 버티는지 본다. CPU, 메모리, 온도, 클럭(thermal throttling)을 1초 간격으로 잰다.
- 조건 4개를 따로 잰다: (a) 대기, (b) network만, (c) vision만, (d) network + vision(배포 구성).
- (a) 대기는 80분을 다 쟀다. (b)는 시작 후 66–68분 사이에 보드가 네트워크에서 사라져 끝내지 못했다(아래 "결과").
- (c), (d), 그리고 2절(카메라 지연, alert 지연)은 카메라를 붙인 뒤에 잰다.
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

#### (a) 대기 (2026-12-06 05:26:57–06:46:57 UTC, 4800 샘플)
| 지표 | 평균 | p95 | 최대 |
|---|---|---|---|
| CPU 전체 (%) | 0.90 | 1.39 | 16.4 |
| CPU 전체, apt 작업 2개 구간 제외 (%) | 0.83 | 1.25 | 8.8 |
| core 1 (%) | 4.2 | 5.9 | 24.8 |
| core 7 (%) | 0.7 | 1.0 | 100 |
| 메모리 사용 (MB) | 705 | 710 | 808 |
| SoC 온도 (°C) | 46.1 | 46.5 | 63.0 |

- core 1이 다른 core보다 높은 것은 측정 도구가 주로 이 core에서 돌기 때문이다(도구 자체 4.1%).
- **throttling 없음:** cooling device가 내내 0이었다. `scaling_max_freq`도 세 클러스터 모두 내내 최대였다.
- **온도는 오르지 않았다.** 처음 5분 평균 46.3 °C에서 마지막 5분 45.5 °C로 내려갔다(1차 fit으로는 run 안에서 −1.3 °C). 실내 온도 변화로 본다. 대기에는 정체 시각이 따로 없다.
- **최대값 두 번은 OS 예약 작업이다**(보드 journal):
  - 05:42:10–05:42:32 `apt-daily.service`, CPU 16.7 s. core 7이 약 20초 동안 100%, SoC 63.0 °C.
  - 06:01:10–06:01:17 `apt-daily-upgrade.service`, CPU 6.6 s.
  - 이런 작업은 조건과 상관없이 OS 타이머로 돈다. 실제 시험 중에도 돌 수 있다.
  - 조건끼리 비교할 때는 이 구간을 뺀 값도 같이 본다. 이제 `python -m tools.resource_monitor journal <run>/res`가 측정 구간의 작업을 `os_jobs.json`으로 뽑고, 요약에 `outside_os_jobs`가 붙는다.
- 메모리 사용이 시간당 10.6 MB씩 늘었다(선형 fit). 80분이면 약 14 MB다.
- 프로세스: 측정 도구 4.1%(core 1개 기준) / 12.4 MB, tailscaled 0.5% / 36 MB.
- 원자료: `data/measured/resource/a_idle/{system.csv.gz, procs.csv.gz, meta.json}`. 요약: `data/measured/resource_use.json`.

#### (b) network만: 미완료 (2026-12-06 07:00 UTC 시작)
- spark3 업로드 120회 중 처음 100회는 성공했다(시작 후 65.7분까지). 68.4분부터 나머지 20회는 모두 연결 실패였다.
- 그때부터 보드가 유선(업로드 서버)과 무선(ssh) 양쪽 모두 응답하지 않는다.
  - 같은 LAN의 spark1에서 ARP 응답도 없다(2026-12-06 16:07 UTC 확인).
  - 보드 자체가 멈췄거나 전원이 나간 것으로 보인다.
- 원인은 보드를 다시 켠 뒤 확인한다:
  - 이전 부팅의 journal(`journalctl -b -1`).
  - 보드에 남은 원자료의 마지막 샘플(온도, 메모리, 프로세스). 측정 도구는 10초마다 파일에 쓴다.
  - 동글 드라이버가 monitor mode로 한 시간 넘게 돈 것은 이번이 처음이다. 그 전 최장은 16분이었다. 다만 이것은 아직 가설이다.
- 3분 스모크 테스트(06:51 UTC)는 정상이었다. 업로드 5/5를 감지했고, 판정 지연 중앙값은 175 ms였다. CPU 평균은 1.8%, demo.live RSS는 126 MB였다.

## 2. 카메라를 붙인 뒤: end-to-end 지연 (TBD, 도구 준비됨)

### 카메라 지연 (`tools/camera_latency.py`)
1. 표시 기기에서 `python -m tools.camera_latency show`를 띄운다.
   - 화면을 새로 그릴 때마다 그 기기의 시각(ms)을 QR과 숫자로 보여 준다.
2. 보드가 실제 파이프라인(`demo.live`, 카메라 1080p 30 fps)으로 그 화면을 300프레임 이상 찍는다.
   - 결과는 `video.mp4`와 `video.frames.csv`(fusion이 쓰는 timestamp)다.
3. 표시 기기가 보드가 아니면 두 시계의 차이를 잰다(`tools/clock_offset.py`: 보드 `serve`, 표시 기기 `probe`).
4. `python -m tools.camera_latency analyze --video <run>/video.mp4 --offset <표시−보드> --out ...`을 실행한다.
   - 지연 = 프레임 timestamp − (화면 시각 − offset).
- 이 값에는 화면 자체의 지연(그리기 → 빛, 최대 한 refresh + 패널 응답)이 들어간다. 그래서 카메라 지연의 상한이다.
- 확인한 것: 합성 영상(지연 80 ms, 1080p, 흐림)에서 60/60 프레임을 읽었고, 중앙값 80.6 ms가 나왔다.
- **확인할 것:** `LiveCamera.read()`는 동기식이다. 루프가 30 fps보다 느리면(vision.total 48 ms) V4L2 버퍼에 오래된 프레임이 쌓인다.
  - 그러면 timestamp(읽은 시각)가 실제 촬영 시각보다 늦어진다. 이 방법은 그 효과까지 그대로 잰다.

### Alert 지연 (`tools/alert_latency.py`)
- 팀원이 B2와 업로드를 동시에 20회 한다. 20은 기존 라이브 세션의 업로드 횟수다.
- 정답 시각:
  - 업로드: 업로드 서버 수신 구간(`server_log.jsonl`, 보드 시계).
  - B2: 시작·끝 레이블. `tools/cue_player.py` 기록 또는 `video.mp4` 프레임 주석이다.
- alert 지연 = alert이 나온 보드 시각(`alerts_wall.csv`) − max(B2 끝, 업로드 끝).
- 같은 실행에서 시간창 근거도 나온다. fusion이 쓰는 감지 event 기준이다(`behavior_detect.csv`, `net_detect.csv`).
  - `post_s` ≥ 감지된 업로드 시작 − 감지된 B2 끝.
  - `pre_s` ≥ 감지된 B2 시작 − 감지된 업로드 끝.
  - 카메라 지연 중앙값을 `vision.camera.pipeline_delay_s`로 빼면, 남는 퍼짐도 `pre_s`에 넣는다.
