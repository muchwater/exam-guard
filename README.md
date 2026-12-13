# exam-guard — 시험장 AI 부정행위 탐지 데모

KAIST On-device AI 텀 프로젝트(Rubik Pi 3, QCS6490).

초소형 카메라나 AI 안경으로 시험지를 촬영하고 무선으로 전송해 생성형 AI의 답을 받는 부정행위를 노린다. 두 신호를 같은 시간 창(time window)에서 결합해 **언제**와 **누가**를 함께 특정한다.

| 신호 | 입력 | 알려 주는 것 | 모듈 |
|---|---|---|---|
| Network event | Wi-Fi **monitor mode** 캡처(우리 기기 MAC만), frame 크기와 inter-arrival time | 이미지 업로드형 전송이 **언제** 있었는가 | `capture/`, `net_event/` |
| Abnormal behavior | 카메라 → pose(NPU) → 좌석별 행동 | **누가**(좌석) 이상 행동을 했는가 | `vision/` |
| Time-Window Fusion | 두 이벤트 | 겹칠 때만 alert(시각 + 좌석) | `fusion/` |

- **monitor mode**: NIC가 채널의 모든 802.11 frame을 OS로 올려 주는 모드.
- **radiotap**: monitor mode에서 frame마다 붙는 metadata header(RSSI, rate, channel 등).
- **inter-arrival time(IAT)**: 같은 기기가 보낸 연속 frame 사이의 시간 간격.

## 범위 (2026-11-27)
수업 데모용이므로 **일반 업로드**만 잡는다.
- 일반 업로드: 부정행위 기기(초소형 카메라, AI 안경)가 다른 통신 없이 사진을 올리는 경우.
- 사진은 1080p 이상으로 가정한다(2026-12-03). 시험지 글자를 읽으려면 고해상도가 필요하기 때문이다.
  - 녹화 계획의 해상도는 1920×1080부터 4000×3000까지다(`configs/default.yaml`, 근거: esp32-camera 3MP·5MP 센서, AI 안경 12MP).
  - 그 전 세션(`dongle_calib1/2`, 합성 데이터)은 VGA–UXGA였다.
- 범위 밖:
  - 같은 기기가 웹 페이지를 열거나 다운로드하는 중에 올리는 업로드. 보드 동글로는 0/8이었다(`docs/monitor_mode_test.md`).
  - LTE·Bluetooth로 보내는 경우(아래 "한계"). 배포 단계의 확장 방향은 `docs/deployment_extensions.md`에 정리했다.
- 코드 반영:
  - 범위 밖 업로드의 정답 레이블에는 `"concurrent"`가 붙는다(`net_event/labels.py`).
  - 평가(`net_event.evaluate`)는 이 업로드를 recall에서 빼고 `out_of_scope`로 따로 보고한다. 이 업로드 위의 event는 오탐으로 세지 않는다.
  - 보정(`net_event.calibrate`)은 이 업로드를 쓰지 않는다.
  - 녹화 계획(`tools/ota_session.py --plan calib`)은 이런 업로드를 더 만들지 않는다.

선행 연구: Lumos(Sharma et al., USENIX Security 2022). 암호화된 802.11 트래픽의 크기와 시간 정보만으로 숨겨진 IoT 기기를 식별한다. `net_event`의 multi-timescale window는 Lumos Algorithm 1을 따른다.

## 구조
```
configs/    모든 수치 파라미터 (+ "# source:" 근거, 근거가 없으면 TBD)
capture/    monitor mode 설정, live sniffer(tcpdump + BPF 우리 MAC 필터), pcap reader/writer, 캡처 실험 스크립트,
            BlockAck 순번으로 MPDU 수 복원(ba_recon: 데이터를 복호하지 못하는 동글용)
net_event/  feature(크기, IAT, burst), rule-based detector, MPDU 수 기반 count rule, window-model detector, 측정·학습
vision/     카메라·녹화(frame timestamp), pose(QNN HTP / ONNX CPU fallback), 좌석 매핑, 행동 인식
fusion/     time-window fusion → alert, 반복 업로드에 걸친 좌석별 증거 누적(seat_evidence)
synth/      측정 분포 기반 합성 pcap / keypoint 생성기
synth/netsim/  명세 기반 802.11 + TCP 시뮬레이터: 이미지 업로드·브라우징 pcap(실측 전 단계, docs/netsim_model.md)
datasets/   공개 데이터 index (ExamCheat-MultiV, CC BY-SA 4.0)
demo/       live 데모(자동 녹화) + 화면(영상 overlay, network timeline, alert log) + 브라우저 화면(web: 원격 클라이언트용)
replay/     녹화된 pcap + 영상으로 전체 pipeline 재생(오프라인 데모)
tools/      TBD 목록, 좌석 표시, 카메라 지연·시계 오차 측정, 연기 cue, RTT/HTTP·TLS 바이트 측정,
            ExamCheat pose 추출·통계, 대용 페이지 이미지, offline 데모 세션 생성(합성 또는 실측 패킷),
            실측 캡처(spark3 monitor 스크립트, 보드 OTA 세션, 보드 동글 세션, 시계 표식→index), pose 양자화·NPU 비교
drivers/    RTL8192EU vendor 드라이버 패치(monitor mode TSFT·LDPC 표시·CRC 오류 프레임)
docs/       조사 결과, 정의 후보, 캡처·녹화 절차, 시간 동기화
common/     공통 event 타입, config(TBD 검사), latency 기록
```
구조는 지시안을 따랐다. 추가한 것은 세 가지다. 모듈들이 같은 event 타입과 config 로더를 써야 해서 `common/`을 만들었고, 측정·보조 스크립트를 `tools/`로 분리했다. 공개 데이터셋 index는 `datasets/`에 두었다.

config는 겹쳐 쓴다(`--config`를 여러 번 주면 뒤의 것이 앞의 것을 덮는다).
- `configs/default.yaml`: 실제 시스템용. 근거가 없는 값은 TBD로 남긴다.
- `configs/netsim_v1_derived.yaml`: 합성 데이터에서 유도한 network detector 값. 잠정값이다.
- `configs/real_dongle_v1_derived.yaml`: 보드 동글로 녹화한 실측 세션에서 보정한 값. detector는 `count_rule`이고 `capture.ba_recon`이 켜져 있다.
- `configs/rubik_live.yaml`: 보드 라이브 데모의 캡처 전달 지연(`capture.delivery_delay_s`, 보드에서 측정).
- `configs/examcheat.yaml`: ExamCheat-MultiV에서 측정한 B1 임계값 제안.

## 설치
**설치, 보드 준비, 데모와 결과 재현의 전체 절차는 `docs/setup_and_execution_manual.md`에 있다.**
```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt
.venv/bin/python -m pytest -q tests        # 하드웨어 없이 전부 실행됨
```
보드(Ubuntu 24.04)에는 `tcpdump`, `iw`, QAIRT runtime(`/usr/lib/libQnnHtp.so`)이 필요하다. Rubik Pi 3 이미지에는 모두 들어 있다(QAIRT 2.46 apt 패키지). onnxruntime만 따로 설치한다.
```bash
python3 -m venv --system-site-packages .venv && .venv/bin/pip install -r requirements-board.txt
```
보드별 설정(실제 MAC, 인터페이스, 채널)은 `configs/site_<이름>.yaml`에 두고 `--config`로 덮어쓴다(틀: `configs/example_site.yaml`). 이 파일은 실제 MAC이 들어 있어 git에 올리지 않는다. 공유한 실측 캡처는 팀 MAC을 `02:00:00:00:00:01`로 바꾼 것이며(`tools/anonymize_run.py`), `configs/demo_site_anon.yaml`로 재생한다. NPU 경로는 `vision/native/README.md`를 본다.

## 실행
```bash
python -m tools.list_tbd                                   # 근거가 비어 있는 파라미터 목록
python -m capture.monitor_setup --check                    # monitor mode 지원 여부
python -m capture.sniffer --out data/raw/x.pcap            # 단독: 캡처
python -m net_event.detector data/raw/x.pcap               # 단독: network detector
python -m vision.pipeline --video data/raw/a.mp4           # 단독: vision
python -m replay.run --pcap x.pcap --video a.mp4 --out data/runs/r1 --render   # 오프라인 전체
.venv/bin/python -m demo.live --run data/runs/live_001 --config ... --monitor --web 8765   # 라이브(자동 녹화, 아래)
```
### 라이브 데모 (보드 동글, 브라우저 화면)
```bash
bash tools/live_session.sh live_demo demo 1 <보드 유선 인터페이스>   # 보드가 업로드 3회·페이지 로드 3회를 하는 동안 라이브 감지
ssh -N -L 8765:127.0.0.1:8765 rubik                                 # 원격 클라이언트에서. 그다음 http://localhost:8765
```
- `demo.live`가 동글을 monitor 모드로 바꾸고 BlockAck로 MPDU를 실시간 복원한다. 판정은 `count_rule`이 하고, 결과는 브라우저로 보낸다(`demo/web.py`).
- 녹화된 `capture.pcap`을 `replay.run`으로 다시 돌리면 라이브와 같은 event가 나온다.
- 다른 기기로 시연하는 방법, tailnet으로 보는 방법, 시연 전 점검은 `docs/live_demo.md`에 있다.
- 웹 화면은 녹화 재생에도 붙는다: `replay.run ... --speed 1 --web 8765`.

### 하드웨어 없이 전체 흐름 (합성 패킷 + ExamCheat 영상)
```bash
python -m synth.netsim.dataset --out data/synth/netsim_v1 --runs-per-preset 8 --browse-duration 300 --workers 24
python -m net_event.calibrate --index data/synth/netsim_v1/index.jsonl --split calib \
    --rule-preset esp32_lan --rule-preset esp32_lan_wifi --rule-preset esp32_wan --rule-preset linux_wan \
    --out-json data/measured/calib_netsim_v1.json --out-config configs/netsim_v1_derived.yaml
python -m net_event.evaluate --index data/synth/netsim_v1/index.jsonl --split eval \
    --config configs/netsim_v1_derived.yaml --detector window_model --out data/measured/eval_window.json
E=data/external/examcheat/V1/V1
python -m tools.make_demo_session --out data/runs/demo_synth --clip $E/nor10.mp4 --clip $E/m16.mp4 \
    --clip $E/n11.mp4 --clip $E/nor11.mp4 --upload-in-class mobile_phone --upload-in-class hidden_notes \
    --preset esp32_lan --mcs 5 --resolution 1280x720
python -m replay.run --pcap data/runs/demo_synth/net.pcap --video data/runs/demo_synth/video.mp4 \
    --out data/runs/demo_synth/replay --config configs/netsim_v1_derived.yaml --config configs/examcheat.yaml \
    --config data/runs/demo_synth/session.yaml --render
```
### 보드 동글 실측 패킷으로 오프라인 데모 (데모 경로)
```bash
S=data/raw/real/dongle_calib1          # tools/dongle_session.sh로 녹화한 세션 (docs/real_capture_runbook.md)
E=data/external/examcheat/V1/V1
python -m capture.ba_recon --in $S/capture.pcap --out $S/recon.pcap --device <team MAC>
python -m tools.make_demo_session --out data/runs/demo_dongle --clip $E/nor10.mp4 --clip $E/m16.mp4 \
    --clip $E/n11.mp4 --clip $E/nor11.mp4 --upload-in-class mobile_phone --upload-in-class hidden_notes \
    --real-session $S --real-device <team MAC> --real-pcap recon.pcap --real-offset 0 --real-resolution 1600x1200
python -m replay.run --pcap data/runs/demo_dongle/net.pcap --video data/runs/demo_dongle/video.mp4 \
    --out data/runs/demo_dongle/replay --config configs/real_dongle_v1_derived.yaml --config configs/examcheat.yaml \
    --config data/runs/demo_dongle/session.yaml --render
```
- 동글은 업로드 데이터를 복호하지 못한다. 그래서 BlockAck로 MPDU 수를 복원한 `recon.pcap`을 쓰고, detector는 `count_rule`이다.
- 실측 업로드 버스트를 영상 클립의 시점에 맞춰 옮긴 composite다. 버스트 안의 패킷과 간격은 실제 값이다.
- 2026-11-27 결과: UXGA 업로드 2회가 모두 `count_rule` event가 됐고, alert 1건(S1)이 났다.
- 같은 경로를 라이브로 돌리는 방법은 위 "라이브 데모"에 있다.

### 팀원 B2 녹화 + 보드 동글 실측 패킷으로 오프라인 데모 (발표용, 2026-12-06)
```bash
python -m tools.make_b2_demo --out data/runs/demo_b2 --real-session data/runs/live_hd4 \
    --scene s02/cue-02 --scene s02/normal@60:upload --scene s02/cue-07:upload --scene s02/cue-14:upload
python -m replay.run --pcap data/runs/demo_b2/net.pcap --video data/runs/demo_b2/video.mp4 \
    --out data/runs/demo_b2/replay --config configs/real_dongle_v1_derived.yaml --config configs/b2_derived.yaml \
    --config data/runs/demo_b2/session.yaml --render
```
- 장면 4개(각 7초): 귀 만지기만, 필기 중 업로드, 안경다리 한 번 누르기 + 업로드, 두 번 누르기 + 업로드.
- 패킷: 보드 라이브 세션(`live_hd4`)의 1080p 이상 업로드 버스트를 시각만 옮겨 붙였다. 팀 MAC은 가짜 주소(`02:00:00:00:00:01`)로 바꿨다.
- 결과(PC):
  - net event 3, B2 event 3(귀 만지기 포함)
  - alert 2: 누르기 두 장면, 좌석 S1
- B2 규칙은 `configs/b2_derived.yaml` 그대로다. 데모 전용 값은 fusion pre/post 0과 카메라 지연 0뿐이다.

### 시험장 5명 영상 + 실측 업로드 패킷으로 end-to-end 데모 (발표용, 2026-12-07)
```bash
python -m tools.make_exam_demo --video data/raw/exam_room/exam_room_5people.mp4 --out data/runs/demo_exam \
    --real-session data/runs/live_hd4 --upload-at 14.5 --upload-at 21.5 --upload-at 35.5 --upload-at 46.0
python -m replay.run --pcap data/runs/demo_exam/net.pcap --video data/runs/demo_exam/video.mp4 \
    --out data/runs/demo_exam/replay --config configs/real_dongle_v1_derived.yaml --config configs/b2_derived.yaml \
    --config data/runs/demo_exam/session.yaml --render
```
- 영상: 팀이 제작한 시험장 장면이다. 연기자 5명(모두 촬영에 동의), 60초, 1620×1080 30 fps이고 git에 넣지 않는다.
  - 앞줄 가운데 사람(S2)이 안경다리를 4번 만진다(약 14.5, 21.5, 35.5, 46초).
  - 다른 사람들도 얼굴이나 머리를 만진다.
- **0단계: 좌석 자동 설정(`vision.seats: auto`, `vision/seat_init.py`).**
  - 처음 1초 동안 잡힌 사람 수의 최빈값을 K로 둔다.
  - 어깨 기준점의 k-medians로 좌석 중심을 잡고, 그 Voronoi 영역을 좌석으로 쓴다. 여유 폭 같은 조정 상수는 없다.
  - 결과는 `replay/seat_init.json`에 남는다.
- 패킷: S2가 만질 때마다 보드 동글 라이브 세션(`live_hd4`)의 실측 업로드 버스트를 하나씩 붙였다. 시각만 옮겼고, MAC은 가짜 주소다.
  - 업로드 시각은 영상 프레임을 보고 정했다. 감지기 출력에서 가져오면 결과가 순환 논리가 된다.
- 보드에서 렌더한 결과(NPU QNN HTP, `replay_npu/render.mp4`):
  - 업로드 event 4/4, B2 event 15건, alert 5건(S2 4, S5 1).
  - 좌석 점수: S2 4/4, p = 3.5×10⁻⁴(보정 0.035).
  - `vision.total` 중앙값 36.8 ms, p90 39.8 ms.
  - 화면 구성:
    - 영상 위: 좌석 영역, 사람별 상태(B2 주황, alert와 특정된 좌석 빨강), 0단계 좌석 설정, alert 배너.
    - 오른쪽 패널: 파이프라인 수치, 좌석별 의심 점수 막대와 α 선, 업로드마다의 점수 그래프.
    - 화면의 숫자는 모두 이 실행에서 나온 값이다.
- 결과(PC, ONNX 자세):
  - 업로드 event 4/4, B2 event 16건(S1 9, S2 4, S4 2, S5 1).
  - alert 5건: S2 4건, 첫 업로드에 우연히 겹친 S5 1건.
  - **좌석 점수:** S2 4/4, p = 3.7×10⁻⁴(좌석 수와 반복 확인으로 보정한 Bonferroni 0.037)로 1위다. 다음은 S5 1/4(p = 0.12), 나머지는 0/4다.
  - 한 번의 alert만으로는 S2와 S5를 가르지 못하지만, 업로드가 반복되면 점수가 한 사람으로 모인다.
- 데모 전용 값: fusion pre/post 0, 카메라 지연 0, 유의수준 α = 0.05(화면에 "특정"으로 표시하는 데만 쓴다).

`session.yaml`에는 데모 전용 값(fusion pre/post 0, min_duration 0)이 들어 있다. 실측값이 아니므로 파일 안에 그렇게 표시해 두었다. ExamCheat 영상을 보여 줄 때는 CC BY-SA 4.0 출처를 함께 표기한다.

각 모듈은 단독 실행할 수 있다. 수치가 `TBD`인 파라미터가 필요한 경로는 `TBDError`로 멈추고 어떤 key인지 알려 준다(임의 값으로 돌지 않음).

## 핵심 설계
- **"언제"는 패킷, "누가"는 vision**: B1(고개 숙임)은 정상 필기와 자세가 겹치지만, 업로드가 없으면 alert를 내지 않는다. 업로드 순간에 여러 좌석이 B1이면, 업로드가 반복될 때 좌석별로 증거를 누적해 한 좌석으로 좁힌다(`fusion/seat_evidence.py`, `docs/seat_evidence.md`). 이 과정에는 조정 상수가 없고, 시험 전체에서 정상 좌석 오지목 확률을 α 이하로 묶는다.
- **replay 우선**: 모든 모듈은 입력 timestamp만 쓰고 wall clock은 쓰지 않는다. 그래서 라이브에서 녹화한 pcap과 영상을 replay하면 같은 결과가 나온다. 동기화 방법은 `docs/time_sync.md`에 있다.
- **detector 교체**: `NetDetector` interface(`update`/`advance`/`flush`) 아래에 세 가지가 있다. 바꿀 때는 `net_event.detector` 설정만 고치면 된다.
  - `RuleDetector`: 크기 기반. 데이터를 복호하는 sniffer용이다.
  - `CountRuleDetector`: MPDU 수 기반. 보드 동글의 BlockAck 복원 스트림용이다.
  - `WindowModelDetector`: logistic 또는 ONNX.
- **NPU + fallback**: pose는 QNN HTP 상주 runner로 돌린다. 실패하면 ONNX Runtime CPU로 넘어간다. stage별 latency(ms)를 `latency.csv`로 남긴다.
- **개인정보**: kernel BPF(`wlan addr1/addr2 <우리 MAC>`)로 다른 기기의 frame을 수집 단계에서 버리고, 읽을 때 한 번 더 거른다. allowlist가 비어 있으면 캡처를 거부한다.

## 현재 상태 (2026-12-03)
- 이상 행동: **B1 고개 숙임 유지 + B2 안경 만지기**로 확정했다.
  - ExamCheat-MultiV에서 B1 `head_drop`은 정상 필기와 구분되지 않았다(frame AUC 0.506).
  - B2는 팀원 연기 녹화(2026-12-05)로 임계값을 정했다(`configs/b2_derived.yaml`, `docs/b2_dataset.md`).
    - 세션 하나를 빼고 평가했을 때 B2 동작 95/97을 감지했다. 평소 시험 행동 30분에서는 4건이 났다.
    - 턱 괴기와 입·턱 만지기와는 구분하지 못한다.
    - 카메라는 팔꿈치와 손목까지 보여야 한다.
  - B1은 아직 팀원 연기 녹화로 다시 측정해야 한다(`docs/examcheat_analysis.md`).
- 좌석 특정: ExamCheat의 정상 행동으로 분석한 결과는 다음과 같다(`docs/seat_evidence.md`).
  - 조건: 30석, 수학(업로드 30회), 촬영 자세 recall 0.8.
  - B1 임계값이 0.227이면 약 6번째 업로드에서 좌석이 특정된다.
  - 정상 좌석 오지목은 0.5% 이하다.
- 네트워크(합성 데이터 eval): 범위 안의 업로드 545회를 rule과 window model 모두 잡았고 오탐은 0이었다.
  - 범위 밖인 브라우징 중 업로드는 참고로 rule 0/9, window model 8/9였다.
  - 합성 결과이므로 실제 성능의 상한으로 본다(`docs/netsim_model.md`).
- monitor mode 실측(`docs/monitor_mode_test.md`): 보드 동글(RTL8192EU)은 다른 기기의 HT 데이터를 복호하지 못한다.
  - 원인은 LDPC다. 보드와 AP가 LDPC를 쓰는데 이 칩에는 LDPC 복호기가 없다. 칩 카운터와 패치한 드라이버(`drivers/`)로 확정했다.
  - **대안: BlockAck 순번으로 MPDU 수를 복원한다(`capture/ba_recon.py`).** spark3 실측과 비교해 순번 개수가 거의 일치했다.
  - 보드 혼자 녹화한 세션 2개로 세션 단위 교차평가를 했다(`count_rule`). 일반 업로드 46/48, 오탐 32분에 1건.
  - **데모 네트워크 경로로 쓴다**(위 "보드 동글 실측 패킷으로 오프라인 데모").
  - **라이브로 돈다**(2026-12-03, `docs/live_demo.md`).
    - 보드 혼자 16분 라이브를 돌렸다. seed는 보정에 쓰지 않은 것이다.
    - 결과: 업로드 24/24, 오탐 0, 감지 지연 중앙값 168 ms. 라이브 event는 녹화 replay와 같았다.
    - 원격 클라이언트는 브라우저로 본다(`demo/web.py`).
    - 1080p 이상 업로드로 보드 세션 2개를 더 돌렸다(각 16분). 업로드 40/40을 감지했고, 오탐은 "오래된 MPDU" 규칙을 넣은 뒤 0이었다.
  - **다른 기기(Wi-Fi 7)에서도 동작한다**(2026-12-03, `docs/live_demo.md`).
    - spark3의 무선(MT7925, EHT)을 업로더로 썼다. 보정값은 보드 세션에서 정한 그대로다.
    - 업로드 19/19, 오탐 0이었다.
    - BlockAck는 legacy 속도로 오갔다. spark3는 256비트 비트맵을 썼다.
- 실측 캡처(`docs/real_capture_spark3.md`): 연구실 머신 spark3의 내장 Wi-Fi(MT7925)로 실제 업로드 패킷을 잡았다.
  - 합성 보정 그대로 적용한 결과: window model 10/10(오탐 4), rule 5/10(오탐 0).
  - 실측 업로드 버스트로 만든 오프라인 데모(composite)에서 net event 2/2, alert 1건(S1)이 나왔다.
  - 데모 경로를 보드 동글로 정했으므로 spark3 재보정은 선택 사항이다. MPDU 크기가 필요할 때만 쓴다(사용자 sudo 1회, `docs/real_capture_runbook.md`).
- NPU(`vision/native/README.md`): pose 모델을 QAIRT 2.46으로 w8a16(가중치 채널별)으로 양자화해 보드 HTP에서 돌린다.
  - vision 전체 시간: 41 ms/frame(약 24 fps). CPU fp32는 316 ms다.
  - 정확도(CPU fp32 대비): 키포인트 오차 중앙값 0.39%, head_drop 편향 −0.016.
  - w8a8은 출력 양자화 때문에 사람을 하나도 검출하지 못했다.
  - B1 임계값은 NPU 백엔드로 다시 측정한다.
- 보드 자원 사용량과 지연(`docs/resource_use.md`):
  - 대기 80분: CPU 0.9%, 46 °C.
  - network만 68분: CPU 1.5%, 47 °C, 52분에 정체.
  - vision만 15분: CPU 25.6%(demo.live core 1.24개), `vision.total` 40 ms, 66.5 °C(최대 73.5 °C).
  - 세 조건 모두 throttling은 없었다.
  - 카메라: Camera Module 3(IMX708), 1080p 14.37 fps.
  - B2 시도 20회 중 12회 감지(신호 밖 2건). 판정 지연은 163 ms다.
  - alert 지연은 구성 요소 실측값으로 계산하면 0.17–0.38초다.
  - network + vision(d)은 못 쟀다. 아이폰 핫스팟(802.11ax)의 BlockAck를 동글이 받지 못했다.
  - 전력은 보드에서 읽을 수 없다. 외부 USB-C PD 측정기가 필요하다.
- 보드 측정(카메라 지연, 좌석)은 아직 하지 않았다. `python -m tools.list_tbd`로 남은 항목을 본다.

## 한계
- 같은 기기가 브라우징·다운로드를 하면서 올리는 업로드는 범위 밖이다. 보드 동글로는 MPDU 크기를 알 수 없어 페이지 다운로드와 구분되지 않는다.
- Wi-Fi로 전송하는 경우만 탐지한다. LTE나 Bluetooth로 휴대폰에 넘긴 뒤 휴대폰이 셀룰러로 업로드하면 sniffer로는 보이지 않는다.
  - 동글은 2.4 GHz의 한 채널만 듣는다. 5/6 GHz와 다른 채널은 동글을 늘려야 한다.
  - 셀룰러는 수신기를 SDR로 바꿔야 하지만, 판정 이후는 그대로 쓸 수 있다. LTE/5G의 배정 정보(DCI)가 암호화되지 않기 때문이다.
  - 둘 다 확인하지 않았다(`docs/deployment_extensions.md`).
- sniffer 하나로는 위치를 알 수 없다. "누가"는 vision이 맡는다.
- 이상 행동 후보(고개 숙임 유지 등)는 정상 필기 자세와 겹친다. 그래서 단독으로 alert를 내지 않고 network event와 겹칠 때만 낸다.
