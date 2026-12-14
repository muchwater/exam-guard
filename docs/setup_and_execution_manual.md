# exam-guard 환경 설정 및 실행 매뉴얼

Rubik Pi 3(Qualcomm QCS6490)에서 도는 시험장 AI 부정행위 탐지 시스템의 설치, 실행, 데모 재현, 결과 재현 절차다. 이 문서만 보고 다른 사람이 같은 결과를 낼 수 있게 썼다.

명령 앞의 표시는 어디서 실행하는지를 뜻한다.

| 표시 | 장치 |
|---|---|
| **[PC]** | 개발용 호스트 PC(x86_64 Linux). 테스트, 오프라인 재생, 모델 변환 |
| **[컨테이너]** | PC의 QAIRT SDK Docker 컨테이너. 모델 변환·양자화만 |
| **[보드]** | Rubik Pi 3. 라이브 탐지, NPU 추론 |
| **[업로더]** | 업로드를 일으키는 팀 소유 기기(보드 자신, 노트북 등) |
| **[클라이언트]** | 결과 화면을 보는 브라우저 |

명령은 모두 저장소 루트(`TeamX_Source_Code/`, 보드에서는 `~/exam-guard`)에서 실행한다.

---

## 0. 제출물 구성

| 항목 | 내용 |
|---|---|
| `TeamX_Source_Code/` | 소스 코드, 설정(`configs/`), 모델(`models/`), 의존성 목록(`requirements*.txt`), 테스트, 측정 요약(`data/measured/`), 문서(`docs/`) |
| `TeamX_Supporting_Materials/` | 재현용 입력(영상, 실측 캡처), 기대 출력, 실행 로그, 측정 원자료. `data/` 아래는 저장소와 같은 경로 구조다(4.2) |
| `TeamX_Demo_Video.mp4` | 시험장 5명 영상 + 실측 업로드 패킷 end-to-end 데모. 보드 NPU(QNN HTP)에서 처리하고 렌더했다 |
| `TeamX_Setup_and_Execution_Manual.md` | 이 문서 |

- 실측 캡처의 팀 기기 MAC은 공개 전에 가짜 주소 `02:00:00:00:00:01`로 바꿨다(`tools/anonymize_run.py`). 이 캡처를 재생할 때는 `configs/demo_site_anon.yaml`을 쓴다.
- 영상에 나오는 사람은 모두 팀원 또는 촬영에 동의한 사람이다.

---

## 1. 시스템 구성: 무엇이 어디서 도는가

**문제:** 초소형 카메라나 AI 안경으로 시험지를 찍어 무선으로 보내고 생성형 AI의 답을 받는 부정행위.
**방법:** 두 신호를 같은 시간 창에서 결합한다.
- **언제:** Wi-Fi monitor mode 패킷으로 이미지 업로드를 감지한다.
- **누가:** 카메라 → 자세 추정(NPU) → 좌석별 행동(B2: 안경 만지기)으로 좌석을 찾는다.
- 업로드가 반복되면 좌석별 증거를 누적해 한 좌석을 통계적으로 특정한다.

```
[업로더: 팀 기기] --Wi-Fi(2.4 GHz)--> [AP]
        │ (공중의 BlockAck)
        ▼
[보드: USB 동글 monitor] → tcpdump(BPF: 팀 MAC만) → BlockAck로 MPDU 수 복원 → count_rule → 업로드 event ─┐
[보드: CSI 카메라 IMX708] → GStreamer → 자세(YOLOv8n-pose, QNN HTP NPU) → 좌석 → B2 규칙 → 행동 event ───┤
                                                                                      time-window fusion → alert
                                                                                      seat evidence → 좌석 순위
                                                                  → 브라우저 화면(SSE) / 영상 렌더 / jsonl 기록
```

| 구성 요소 | 실행 장치 | 코드 |
|---|---|---|
| monitor 캡처, MAC 필터, BlockAck 복원 | **보드** | `capture/` |
| 업로드 판정(`count_rule`) | **보드** | `net_event/` |
| 카메라, 자세 추정(NPU), 좌석, 행동 판정 | **보드** | `vision/`, `vision/native/qnn_runner.cpp` |
| fusion, 좌석 증거 | **보드** | `fusion/` |
| 라이브 실행과 화면 서버 | **보드** | `demo/live.py`, `demo/web.py` |
| 결과 화면 | **클라이언트** 브라우저 | `demo/web/index.html` |
| 시험용 업로드 서버(보드 유선 포트의 netns) | **보드** | `tools/ota_netns.sh`, `capture/upload_server.py` |
| 업로드 계획 실행 | **업로더**(보드 wlan0 또는 다른 팀 기기) | `tools/ota_session.py`, `tools/remote_uploads.sh` |
| 오프라인 재생(같은 파이프라인), 테스트, 평가, 그림 | **PC** 또는 보드 | `replay/`, `tests/`, `tools/` |
| ONNX → DLC 변환, 양자화 | **PC 컨테이너**(QAIRT SDK) | 4.3 |
| DLC → HTP context binary, runner 빌드 | **보드** | 4.4 |

외부 서버는 쓰지 않는다. 라이브 탐지는 보드 하나에서 끝나고, 인터넷 없이 동작한다.

---

## 2. 하드웨어와 운영 환경

### 2.1 Rubik Pi 3
| 항목 | 값 |
|---|---|
| SoC | Qualcomm QCS6490 (CPU 8코어, Hexagon NPU HTP v68) |
| OS 이미지 | Ubuntu 24.04.5 LTS (Rubik Pi 3 공식 이미지), kernel `6.8.0-1089-qcom` |
| NPU runtime | QAIRT 2.46 (apt, `v2.46.0.260424121129`): `/usr/lib/libQnnHtp.so`, `libQnnModelDlc.so`, `qnn-context-binary-generator`, `/usr/include/QNN` |
| Python | 시스템 `python3` 3.12, apt `python3-numpy` 1.26.4, `python3-yaml`, `python3-opencv` 4.6(GStreamer 포함) |
| 도구 | `tcpdump`, `iw`, `nmcli`, `g++`, `ffmpeg`(H.264 인코딩), `gst-launch-1.0` |
| 메모리 | 약 7.3 GB(MemTotal) |
| 사용자 | `ubuntu`. `demo.live`는 `tcpdump`, `ip`, `iw`를 `sudo -n`으로 부르므로 암호 없는 sudo가 되어야 한다 |

### 2.2 주변기기와 연결
| 장치 | 모델 | 연결 | 용도 |
|---|---|---|---|
| Wi-Fi 캡처 동글 | RTL8192EU USB (USB ID `0bda:818b`) | 보드 USB | 2.4 GHz monitor mode 캡처 |
| 카메라 | Raspberry Pi Camera Module 3 (Sony IMX708) | 보드 CSI 슬롯 0, 22핀 0.5 mm FPC 케이블(Pi 5용 Standard–Mini) | 시험장 영상 |
| 유선 네트워크 | USB 이더넷 어댑터(`enx…`) | 보드 USB ↔ LAN | SSH, 원격 화면, 시험용 업로드 서버. **기본 경로는 유선이어야 한다**(11장) |
| 보드 내장 Wi-Fi | AP6256 (`wlan0`) | AP에 연결, 2.4 GHz 고정 | 보드가 스스로 업로더가 될 때만 |
| AP | 2.4 GHz 802.11n/ax AP | — | 업로더가 붙는 AP. BlockAck를 legacy 속도로 보내야 한다(11장) |
| 전원 | USB-C PD 어댑터 | 보드 | — |

### 2.3 호스트 PC
- x86_64 Linux(개발은 Ubuntu 계열에서 했다), Python 3.12, [uv](https://github.com/astral-sh/uv)(선택).
- 모델 변환을 다시 할 때만 Docker와 QAIRT SDK 2.46.0.260424(약 1.8 GB)가 필요하다. 변환된 모델은 제출물에 들어 있다.
- GPU는 필요 없다. 오프라인 재생은 ONNX Runtime CPU로 돈다.

---

## 3. 소프트웨어 의존성

| 장치 | 패키지 | 버전 | 설치 |
|---|---|---|---|
| PC | Python | 3.12 | 배포판 또는 `uv python install 3.12` |
| PC | numpy, PyYAML, opencv-python-headless, onnxruntime, pytest, pillow | `requirements.txt`에 고정(2.5.5 / 6.0.4 / 5.1.0.95 / 1.32.0 / 9.2.0 / 13.0.0) | 4.1 |
| 보드 | numpy, PyYAML, OpenCV(GStreamer) | 보드 이미지의 apt 패키지 | 기본 설치 |
| 보드 | onnxruntime | `requirements-board.txt` (CPU fallback 전용) | 4.4 |
| 보드 | QAIRT runtime | 2.46 (apt) | 보드 이미지 기본 |
| 컨테이너 | QAIRT SDK | 2.46.0.260424 (보드 runtime과 같은 빌드) | 4.3 |
| 컨테이너 | Python | 3.10 (QAIRT SDK 요구) | 4.3 |
| 보드 | 동글 드라이버 | `Mange/rtl8192eu-linux-driver` commit `c629cc9` + `linux-headers-6.8.0-1089-qcom` | 4.5 |

---

## 4. 준비

### 4.1 [PC] 설치와 테스트
```bash
cd TeamX_Source_Code
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt
#   uv가 없으면: python3.12 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m pytest -q tests
```
- 성공: `73 passed, 1 skipped`. 건너뛰는 1개는 ExamCheat-MultiV 데이터셋을 받아야 도는 테스트다.
- 하드웨어는 필요 없다.
- 이후 명령의 `python`은 `.venv/bin/python`이다.

### 4.2 [PC] 재현용 자료 합치기
`TeamX_Supporting_Materials/data/`는 저장소의 `data/`와 경로가 같다. 소스 폴더에 합친다.
```bash
cp -r ../TeamX_Supporting_Materials/data/. data/
```
| 경로 | 내용 |
|---|---|
| `data/raw/exam_room/exam_room_5people.mp4` | 팀이 제작한 시험장 영상(연기자 5명, 촬영 동의, 60초, 1620×1080, 30 fps) |
| `data/runs/live_hd4/` | 보드 동글 라이브 세션(1080p 이상 업로드 20회): `capture.pcap`, 정답, 라이브 event |
| `data/runs/demo_exam/` | 시험장 데모 입력(`video.mp4`, `net.pcap`, `session.yaml`)과 기대 출력(`replay_pc/`, `replay_npu/`) |
| `data/runs/demo_b2/`, `data/runs/demo_dongle/` | 이전 데모 입력과 출력 |
| `data/raw/real/dongle_calib1/`, `dongle_calib2/`, `index_dongle.jsonl` | 보드 혼자 녹화한 보정·평가 세션(교차평가용) |
| `data/raw/real/spark3_20261126/`, `index.jsonl` | 복호 가능한 sniffer(spark3, MT7925)로 잡은 기준 캡처(BlockAck 복원 검증용) |
| `data/runs/mac_view1/`, `data/runs/_live_logs/` | 라이브 실행 기록과 로그 |
| `data/runs/res_*/` | 보드 자원 사용량·B2 시도 실행 기록(`res_qr_trials/video.mp4`: 보드 카메라 녹화) |
| `data/derived/b2/` | 팀원 B2 녹화에서 뽑은 자세(`poses_onnx/`, `poses_qnn/`)와 클립 목록. 원본 영상(약 12 GB)은 넣지 않았다 |
| `data/derived/examcheat/` | ExamCheat-MultiV(CC BY-SA 4.0)에서 뽑은 프레임별 자세 feature |
| `data/derived/pose_quant/` | 양자화 보정 입력 100장, 검증 입력 60장 |
| `data/synth/netsim_v1/` | 명세 기반 시뮬레이터로 만든 합성 업로드·브라우징 캡처 |

### 4.3 [PC/컨테이너] 모델 준비 (선택: 결과물은 `models/`에 있다)
| 파일 | 설명 |
|---|---|
| `models/pose.onnx` | Ultralytics YOLOv8n-pose(8.3.40, COCO-pose, AGPL-3.0)의 ONNX export. 입력 `images` 1×3×640×640, 출력 `output0` 1×56×8400 |
| `models/pose_w8a16pc.dlc` | QAIRT DLC, 가중치 8 bit 채널별 + 활성값 16 bit 양자화. **배포 모델** |
| `models/pose_htp.bin` | 보드에서 위 DLC로 만든 HTP context binary(4.4). 보드 runtime 버전에 묶여 있으므로 보드에서 다시 만드는 것을 기본으로 한다 |

1. ONNX export ([PC], Ultralytics 8.3.40):
   ```bash
   pip install ultralytics==8.3.40
   yolo export model=yolov8n-pose.pt format=onnx imgsz=640
   ```
2. 양자화 보정 입력 ([PC], 결과는 제출물 `data/derived/pose_quant/`에 있다. 다시 만들려면 ExamCheat-MultiV를 `data/external/examcheat`에 받아야 한다):
   ```bash
   python -m tools.pose_quant_data --out data/derived/pose_quant --n-calib 100 --n-eval 60 --path-prefix /workspace/exam-guard/
   ```
3. 변환과 양자화 ([컨테이너]). 저장소를 컨테이너의 `/workspace/exam-guard`로 마운트한다.
   ```bash
   source /workspace/venvs/qairt/bin/activate          # Python 3.10 venv
   export QAIRT_ROOT=/workspace/sdk/qairt/2.46.0.260424 && source $QAIRT_ROOT/bin/envsetup.sh
   cd /workspace/exam-guard
   qairt-converter --input_network models/pose.onnx --output_path models/pose.dlc
   qairt-quantizer --input_dlc models/pose.dlc --input_list data/derived/pose_quant/calib/input_list.txt \
       --output_dlc models/pose_w8a16pc.dlc --act_bitwidth 16 --weights_bitwidth 8 --use_per_channel_quantization
   ```
   - QCS6490 HTP(v68)는 부동소수점을 지원하지 않아서 양자화가 필요하다.
   - w8a8은 쓰지 않는다. 출력 텐서 하나에 박스 좌표(0–640)와 신뢰도(0–1)가 섞여 있어서 사람을 하나도 검출하지 못했다(`vision/native/README.md`).

### 4.4 [보드] 코드, 모델, NPU runner
```bash
# [PC] 소스와 모델을 보드로 복사 (보드 SSH 이름을 rubik이라고 하면)
rsync -a --exclude .venv --exclude data/raw --exclude data/synth --exclude data/derived TeamX_Source_Code/ rubik:~/exam-guard/

# [보드]
cd ~/exam-guard
python3 -m venv --system-site-packages .venv && .venv/bin/pip install -r requirements-board.txt
qnn-context-binary-generator --backend /usr/lib/libQnnHtp.so --model /usr/lib/libQnnModelDlc.so \
    --dlc_path models/pose_w8a16pc.dlc --binary_file pose_htp --output_dir models      # -> models/pose_htp.bin
g++ -O2 -std=c++17 -I/usr/include -I/usr/include/QNN -o vision/native/qnn_runner vision/native/qnn_runner.cpp -ldl
```
- 같은 QAIRT 2.46 runtime에서 다시 만든 `pose_htp.bin`은 제출한 `models/pose_htp.bin`과 바이트 단위로 같았다(2026-12-14 보드에서 확인, SHA-256 `6f2a3c20…`). 제출 파일을 그대로 써도 되고 다시 만들어도 된다.
- 단위 테스트는 PC에서 돌린다(4.1). `requirements-board.txt`에는 pytest가 없으므로, 보드에서도 돌리려면 `.venv/bin/pip install pytest`를 먼저 한다.
- NPU 경로 확인: 영상 하나를 처리해 단계별 지연을 본다.
  ```bash
  .venv/bin/python -m vision.pipeline --video data/runs/demo_exam/video.mp4 --config configs/b2_derived.yaml \
      --config data/runs/demo_exam/session.yaml --latency-csv /tmp/lat.csv
  ```
  - 로그 첫 줄이 `pose backend: QNN HTP (models/pose_htp.bin)`이면 NPU로 돈다.
  - 실패하면(파일 없음, HTP 오류) 자동으로 ONNX Runtime CPU로 넘어가고 그렇게 로그를 남긴다. 지연 기록에도 `vision.inference[qnn-htp]`와 `vision.inference[onnx-cpu]`가 따로 남는다.
- 기대 지연: 프레임당 `vision.total` 약 37–41 ms(NPU). CPU fp32는 약 300 ms다.

### 4.5 [보드] Wi-Fi 동글 드라이버 (라이브 네트워크 탐지)
커널 기본 드라이버(`rtl8xxxu`)는 monitor mode에서 BlockAck를 올려 주지 않았다. vendor 드라이버를 빌드한다.
```bash
sudo apt install linux-headers-$(uname -r)
git clone https://github.com/Mange/rtl8192eu-linux-driver ~/drivers/rtl8192eu-eg && cd ~/drivers/rtl8192eu-eg
git checkout c629cc9
git apply ~/exam-guard/drivers/rtl8192eu_monitor_meta.patch     # 선택: 진단용 메타데이터(LDPC, TSFT). 탐지에는 없어도 된다
make -j8 CONFIG_PLATFORM_I386_PC=n CONFIG_PLATFORM_ARM_AARCH64=y
sudo rmmod rtl8xxxu 2>/dev/null; sudo insmod ./8192eu.ko        # 부팅마다 한 번
iw dev                                                            # 동글 인터페이스 이름(wlx…) 확인
cd ~/exam-guard && .venv/bin/python -m capture.monitor_setup --check --config configs/site_<이름>.yaml
```
- `iw dev <동글> set type monitor`가 `Operation not permitted (-1)`로 실패하면 드라이버를 다시 올린다: `sudo rmmod 8192eu; sudo insmod ~/drivers/rtl8192eu-eg/8192eu.ko`.
- 동글은 2.4 GHz만 받는다. 업로더가 붙은 AP 채널(2.4 GHz)을 설정 파일에 적는다.

### 4.6 [보드] 카메라
1. 보드 전원을 끄고 CSI 슬롯 0에 Camera Module 3을 꽂는다. 래치가 닫혀야 한다.
2. 센서는 카메라 서비스가 시작될 때만 인식된다. 꽂은 뒤 재시작한다:
   ```bash
   sudo systemctl restart --no-block cam-server
   journalctl -b | grep -i "probe success"        # sensor_id:0x708 이 보이면 정상
   ```
3. 프레임을 직접 확인한다(색, 화면 배치, 사람이 다 보이는지):
   ```bash
   .venv/bin/python -m vision.pipeline --live --config configs/camera_imx708_1080p.yaml --config configs/b2_derived.yaml \
       --config configs/seat_full_frame.yaml --show          # 모니터가 없으면 --show 대신 --dump-keypoints /tmp/k.jsonl
   ```
   - `configs/camera_imx708_1080p.yaml`이 확정 모드다: 1920×1080, 실제 14.37 fps, `frc-mode=capture-request`, `videoconvert`(11장).
4. 좌석: 여러 명이면 `vision.seats: auto`(처음 1초에서 자동 설정, `vision/seat_init.py`). 한 명이면 `configs/seat_full_frame.yaml`.

### 4.7 [보드] 사이트 설정과 네트워크
1. `configs/example_site.yaml`을 `configs/site_<이름>.yaml`로 복사하고 채운다. 이 파일은 실제 MAC이 들어가므로 git에 올리지 않는다(`.gitignore`).
   - `capture.iface`: 동글 인터페이스(`iw dev`).
   - `capture.channel`: 업로더가 붙은 AP의 2.4 GHz 채널(`iw dev wlan0 link`의 freq).
   - `capture.allowed_macs`: **팀이 소유한 기기의 MAC만.** 비어 있으면 캡처를 거부한다. 다른 기기의 프레임은 커널 BPF가 수집 단계에서 버린다.
2. 보드의 기본 경로는 유선이어야 한다(`ip route get 1.1.1.1`이 `enx…`). 화면 트래픽이 `wlan0`으로 나가면 보드의 업로드로 세어진다.
3. 보드가 업로더일 때: `wlan0` 프로필을 2.4 GHz로 고정한다: `sudo nmcli connection modify <SSID> 802-11-wireless.band bg`.

---

## 5. 실행 명령

### 5.1 진입점
| 진입점 | 장치 | 하는 일 |
|---|---|---|
| `python -m replay.run` | PC/보드 | **오프라인 메인.** 녹화된 pcap + 영상을 라이브와 같은 파이프라인으로 재생하고 결과와 렌더 영상을 낸다 |
| `python -m demo.live` | 보드 | **라이브 메인.** 동글 캡처 + 카메라 → 파이프라인 → 브라우저 화면. 실행마다 입력을 녹화한다 |
| `bash tools/live_session.sh` | 보드 | 보드가 업로더가 되는 자동 라이브 시연(업로드 서버, 업로드 계획, `demo.live`를 함께 띄움) |
| `bash tools/remote_session.sh` | 보드 | 다른 팀 기기가 업로더인 라이브 시연 |
| `python -m tools.make_exam_demo` | PC | 시험장 영상 + 실측 업로드 버스트로 데모 입력을 만든다 |

모듈은 각각 단독으로도 돈다(5.6).

### 5.2 [PC] 시험장 end-to-end 데모 (제출 샘플 입력)
```bash
python -m replay.run --pcap data/runs/demo_exam/net.pcap --video data/runs/demo_exam/video.mp4 \
    --out data/runs/demo_exam/replay_check --config configs/real_dongle_v1_derived.yaml \
    --config configs/b2_derived.yaml --config data/runs/demo_exam/session.yaml --render
```
- 걸리는 시간: PC CPU에서 몇 분(1,800 프레임, ONNX).
- 성공하면 마지막에 다음이 출력된다(6장):
  ```
  [EVIDENCE] device 02:00:00:00:00:01: top seat S2 matched 4/4 uploads, p=0.000369 (Bonferroni 0.0369)
  4 net events, 16 behavior events, 5 alerts
  ```
- 출력 파일은 `data/runs/demo_exam/replay_pc/`의 기대 출력과 같아야 한다(`cmp`로 비교).

### 5.3 [보드] 같은 데모를 NPU로 (제출 데모 영상)
7장에 정리했다.

### 5.4 [보드] 라이브 네트워크 탐지: 보드가 업로더
```bash
bash tools/live_session.sh live_demo demo 1 auto        # 약 2분: 업로드 3회 + 페이지 로드 3회
bash tools/live_session.sh live_calib calib 3 auto      # 약 16분: 업로드 24회 + 배경 트래픽
```
- `configs/site_rubik.yaml`이 필요하다(4.7). 스크립트가 AP 채널과 wlan0 트래픽을 먼저 확인하고, 다르면 이유를 출력하고 멈춘다.
- [클라이언트] `ssh -N -L 8765:127.0.0.1:8765 rubik` 후 `http://localhost:8765`.
  - tailnet으로 보려면 마지막 인자로 `"$(tailscale ip -4):8765"`를 주고 `http://<보드 tailnet 이름>:8765`를 연다.
- 결과: `data/runs/<이름>/`에 `capture.pcap`(원본 캡처), `net_events.jsonl`, `live_stats.json`, 정답 `session/uploads.labels.jsonl`.
- 평가: `python -m net_event.evaluate`(8장 E2).

### 5.5 [보드] 라이브: 카메라 + 네트워크
```bash
.venv/bin/python -m demo.live --run data/runs/live_cam --config configs/site_<이름>.yaml \
    --config configs/real_dongle_v1_derived.yaml --config configs/rubik_live.yaml \
    --config configs/camera_imx708_1080p.yaml --config configs/b2_derived.yaml \
    --config configs/seat_full_frame.yaml --config configs/fusion_trial_window.yaml \
    --monitor --no-show --web 8765
```
- 화면에 자세와 좌석을 그린 카메라 영상(`/video.mjpg`)이 함께 나온다.
- `fusion.pre_s`/`post_s`는 아직 측정값이 없다(TBD). 위 명령은 시험용 임시 창(`configs/fusion_trial_window.yaml`, 3초)을 쓴다. 이 값은 alert이 나는지만 정하고 alert 시각에는 영향이 없다.
- 다른 팀 기기를 업로더로 쓰는 절차(계획 내보내기, `tools/remote_uploads.sh`, 정답 만들기)는 `docs/live_demo.md` 2-1에 있다.
  - 이 방법은 AP가 BlockAck를 legacy 속도로 보내고 기기가 A-MPDU를 쓸 때만 동작한다(11장).

### 5.6 단독 모듈
```bash
python -m tools.list_tbd                                                    # 근거가 비어 있는 파라미터 목록
python -m capture.monitor_setup --check --config configs/site_<이름>.yaml   # [보드] monitor mode 지원 여부
python -m capture.sniffer --out data/raw/x.pcap --config configs/site_<이름>.yaml   # [보드] 캡처만
python -m capture.ba_recon --in capture.pcap --out recon.pcap --device <팀 MAC>      # BlockAck → MPDU 수 복원
python -m net_event.detector data/raw/x.pcap --config configs/real_dongle_v1_derived.yaml   # 업로드 판정만
python -m vision.pipeline --video <영상> --config configs/b2_derived.yaml --config <좌석 설정> [--latency-csv lat.csv]   # 자세 → 좌석 → 행동만
python -m replay.run --pcap <pcap> --out <dir> --config ... --speed 1 --web 8765   # 녹화본을 브라우저 화면으로
```
- 근거가 없는 파라미터(`TBD`)가 필요한 경로는 `TBDError`로 멈추고 어떤 key인지 알려 준다. 임의 값으로 돌지 않는다.

---

## 6. 입력과 기대 출력

### 6.1 시험장 데모
| 구분 | 경로 | 설명 |
|---|---|---|
| 입력 | `data/runs/demo_exam/video.mp4` (+ `video.frames.csv`, `video.meta.json`) | 시험장 영상. 프레임 시각 = 프레임 번호 / 30 fps |
| 입력 | `data/runs/demo_exam/net.pcap` | 보드 동글 실측 업로드 버스트 4개를 S2의 안경 만지기 시각(14.5, 21.5, 35.5, 46.0초)에 옮겨 붙인 캡처 |
| 입력 | `data/runs/demo_exam/session.yaml` | 데모 전용 설정(아래) |
| 기대 출력(PC, ONNX) | `data/runs/demo_exam/replay_pc/` | `alerts.jsonl`(5건), `net_events.jsonl`(4건), `behavior_events.jsonl`(16건), `seat_evidence.json`, `seat_init.json`, `latency.csv`, `render.mp4` |
| 기대 출력(보드, NPU) | `data/runs/demo_exam/replay_npu/` | 같은 파일. B2 event 15건, S2 p = 3.5×10⁻⁴ (보정 0.035), `render_h264.mp4` |

성공 판단:
- `seat_init.json`: 좌석 5개(S1–S5).
- `net_events.jsonl`: 업로드 4건(14.51, 21.53, 35.51, 46.01초 시작).
- `alerts.jsonl`: S2 4건(업로드마다) + S5 1건(첫 업로드에 우연히 겹침).
- `seat_evidence.json`: 1위 S2, 4/4 일치, Bonferroni 보정 p < 0.05 → 화면에 `IDENTIFIED: S2`.

`session.yaml`의 데모 전용 값(실측값이 아니며 파일 안에 그렇게 적었다):
- `fusion.pre_s`/`post_s` = 0: 업로드를 만지는 시각에 놓았으므로 같은 시계다.
- `vision.camera.pipeline_delay_s` = 0: 파일 재생이라 카메라 지연이 없다.
- `fusion.evidence.alpha` = 0.05: 화면에 "특정"을 표시하는 기준으로만 쓴다.

### 6.2 출력 파일 형식
| 파일 | 한 줄(또는 내용) |
|---|---|
| `net_events.jsonl` | `t_start`, `t_end`, `device`, `score`, `detector`, `features`(올린/내려받은 MPDU 수, 비율) |
| `behavior_events.jsonl` | `t_start`, `t_end`, `seat`, `label`(`glasses_touch`) |
| `alerts.jsonl` | 경고 시각, 좌석, 행동 구간, 업로드 구간 |
| `seat_evidence.json` | 기기별 좌석 순위: 일치 수, p값, Bonferroni 보정 p값, 특정 여부 |
| `seat_init.json` | 0단계 좌석 설정: 사용 프레임 수, 사람 수 분포, 좌석 다각형 |
| `latency.csv` | 단계별 처리 시간(ms): `vision.preprocess`, `vision.inference[qnn-htp]`, `vision.inference.npu_execute`, `vision.total`, `net.detector`, `fusion` 등 |
| `live_stats.json`(라이브) | 받은 프레임 수, BlockAck 종류별 수, 도착 지연 분포, 늦은 프레임 수(0이어야 함) |

---

## 7. 데모 영상 재현 (`TeamX_Demo_Video.mp4`)

1. **[PC] 데모 입력 만들기.** 실측 업로드 버스트는 익명화된 `live_hd4`에서 가져온다.
   ```bash
   python -m tools.make_exam_demo --video data/raw/exam_room/exam_room_5people.mp4 --out data/runs/demo_exam \
       --real-session data/runs/live_hd4 --upload-at 14.5 --upload-at 21.5 --upload-at 35.5 --upload-at 46.0 \
       --site configs/demo_site_anon.yaml
   ```
   - 업로드 시각은 영상 프레임을 보고 정한 S2의 안경 만지기 시각이다. 감지기 출력에서 가져오면 순환 논리가 된다.
   - 결과 `net.pcap`은 제출한 `data/runs/demo_exam/net.pcap`과 바이트 단위로 같다.
2. **[PC → 보드] 입력 복사.**
   ```bash
   rsync -a data/runs/demo_exam/{video.mp4,video.frames.csv,video.meta.json,net.pcap,session.yaml} rubik:~/exam-guard/data/runs/demo_exam/
   ```
3. **[보드] NPU로 처리하고 렌더.**
   ```bash
   cd ~/exam-guard
   .venv/bin/python -m replay.run --pcap data/runs/demo_exam/net.pcap --video data/runs/demo_exam/video.mp4 \
       --out data/runs/demo_exam/replay_npu --config configs/real_dongle_v1_derived.yaml \
       --config configs/b2_derived.yaml --config data/runs/demo_exam/session.yaml --render 2>&1 | tee data/runs/demo_exam/replay_npu.log
   ffmpeg -y -i data/runs/demo_exam/replay_npu/render.mp4 -c:v libx264 -pix_fmt yuv420p -crf 23 data/runs/demo_exam/replay_npu/render_h264.mp4
   ```
   - 로그 첫 줄 `pose backend: QNN HTP (models/pose_htp.bin)`이 NPU로 돌았다는 표시다. 화면 오른쪽 패널에도 백엔드가 나온다.
   - 출력 5개 파일(`alerts.jsonl`, `net_events.jsonl`, `behavior_events.jsonl`, `seat_evidence.json`, `seat_init.json`)은 `replay_npu/`의 기대 출력과 같아야 한다(`cmp`). 2026-12-14 제출본 소스로 보드에서 다시 돌려 모두 같았다.
   - PC(ONNX fp32)의 `replay_pc/`와는 파일 내용이 조금 다르다. 양자화(w8a16)로 키포인트가 조금 달라져 B2 event가 16건 대 15건이고 행동 구간 경계가 한 프레임쯤 다르다. alert는 둘 다 같은 좌석의 5건이다.
   - 렌더(`render.mp4`, OpenCV mp4v)는 크기가 커서 H.264로 다시 인코딩했다. 내용은 같다.
4. 화면 구성:
   - 영상 위: 좌석 영역(Voronoi), 0단계 좌석 설정, 사람별 상태(좌석 색 / B2 주황 / alert·특정 빨강), alert 배너.
   - 오른쪽 패널: 파이프라인 수치(자세 백엔드, `vision.total`, 프레임 수, Wi-Fi 프레임, 복원한 MPDU, event 수), alert 기록, 좌석별 의심 점수(−log10 보정 p)와 α 선, 업로드마다의 점수 그래프.
   - 아래: 좌석 색으로 칠한 타임라인.
   - 화면의 숫자는 모두 그 실행에서 나온 값이다.

---

## 8. 결과 재현

보고서의 주요 수치를 다시 내는 방법이다. "장치"는 실행 장치다. 하드웨어가 필요한 측정은 녹화본으로 판정 부분을 PC에서 다시 확인할 수 있게 했다.

| # | 결과 | 장치 | 입력 | 명령 | 기대 값 |
|---|---|---|---|---|---|
| E1 | 업로드 판정 교차평가(보정 1 → 평가 2) | PC | `data/raw/real/index_dongle.jsonl` | `python -m net_event.evaluate --index data/raw/real/index_dongle.jsonl --split eval --config configs/real_dongle_v1_derived.yaml --detector count_rule --out /tmp/eval.json` | 업로드 24/24, 오탐 0 (`data/measured/eval_real_dongle_v1_count_rule.json`) |
| E1b | 보정값 도출 | PC | 같은 index | `python -m net_event.calibrate --index data/raw/real/index_dongle.jsonl --split calib --rule-preset dongle_board --out-json /tmp/calib.json --out-config /tmp/calib.yaml` | `min_up_mpdus` 90, `min_up_share` 0.592 (`configs/real_dongle_v1_derived.yaml`) |
| E2 | 라이브 업로드 탐지(보드 혼자, 미사용 seed) | 보드 | 동글 + 보드 wlan0 | `bash tools/live_session.sh live_calib3 calib 3 auto` → `python -m net_event.evaluate`(`docs/live_demo.md`) | 24/24, 오탐 0, 감지 지연 중앙값 168 ms |
| E2b | 라이브 = 재생 | PC | `data/runs/live_hd4/capture.pcap` | `python -m replay.run --pcap data/runs/live_hd4/capture.pcap --out /tmp/r --config configs/demo_site_anon.yaml --config configs/real_dongle_v1_derived.yaml --config configs/rubik_live.yaml --config configs/ba_recon_no_stale.yaml` | event 20건. 시작·끝 시각(µs)과 MPDU 수가 라이브 결과 `data/runs/live_hd4/net_events.jsonl`과 같다. 마지막 설정을 빼면(지금 규칙) 같은 20건을 잡고, 시작이 최대 4 ms 늦고 MPDU가 몇 개 적다. 이 세션은 "오래된 순번" 규칙을 넣기 전에 녹화했다 |
| E3 | B2 규칙(세션 하나 빼고 평가) | PC | `data/derived/b2/poses_onnx` | `python -m tools.b2_eval --poses data/derived/b2/poses_onnx` | B2 동작 95/97, 턱 괴기 4/4 오탐, 평소 시험 행동 30분에 4건 (`docs/b2_dataset.md`) |
| E4 | NPU 양자화 비교 | 보드 | `data/derived/pose_quant/eval` | context binary를 변형별로 만든 뒤 `python -m tools.pose_backend_compare --frames data/derived/pose_quant/eval --ctx w8a16pc=models/pose_htp.bin --out /tmp/cmp.json` | 키포인트 오차 중앙값 0.39%, head_drop 편향 −0.016, NPU 실행 14.1 ms (`data/measured/pose_backend_compare.json`) |
| E5 | 파이프라인 지연 | 보드 | `data/runs/demo_exam/video.mp4` | 4.4의 `vision.pipeline` 명령 | `vision.total` 37–41 ms (CPU 약 300 ms) |
| E6 | 시험장 end-to-end | PC / 보드 | `data/runs/demo_exam/` | 5.2, 7장 | S2 4/4, p = 3.7×10⁻⁴(PC) / 3.5×10⁻⁴(NPU), alert 5 |
| E7 | 보드 자원 사용량 | 보드 | — | `bash tools/resource_session.sh a <이름> 4800` (b, c는 `docs/resource_use.md` 1장) | (a) CPU 0.9%, 46 °C / (b) 1.5%, 47 °C / (c) 25.6%, 66.5 °C, throttling 없음 |
| E7b | 자원 사용량 요약 | PC | `data/measured/resource/` | `python -m tools.resource_monitor summarize data/measured/resource/a_idle data/measured/resource/b_network data/measured/resource/c_vision --live "" --live "" --live data/measured/resource/c_vision --out /tmp/res.json` | `data/measured/resource_use.json`과 값 1,450개가 모두 같다 |
| E8 | 라이브 B2 시도 | 보드 + 노트북 브라우저 | 카메라 | `EG_TRIAL_IMAGES=<JPEG 폴더> EG_SEAT_CFG=configs/seat_kaist_desk.yaml bash tools/resource_session.sh c <이름> 420 - configs/camera_imx708_1080p.yaml`, 노트북에서 `/trials` 페이지 | 20회 중 12회 감지, 판정 지연 중앙값 163 ms (`data/measured/trials_20261207/`) |
| E9 | 합성 데이터 업로드 판정 | PC | `data/synth/netsim_v1` | README "하드웨어 없이 전체 흐름"의 `net_event.calibrate`, `net_event.evaluate` | 범위 안 업로드 545회 모두 감지, 오탐 0 (`data/measured/eval_netsim_v1_*.json`) |
| E10 | 좌석 특정까지 필요한 업로드 수(분석) | PC | `data/derived/examcheat` | `python -m tools.seat_evidence_sim ...` (`docs/seat_evidence.md`) | 30석, recall 0.8, 임계값 0.227에서 약 6번째 업로드 (`data/measured/seat_evidence_sim_math.json`) |
| E11 | BlockAck 복원 검증 | PC | `data/raw/real/spark3_20261126` | `docs/monitor_mode_test.md` "BlockAck로 MPDU 수 복원" | 복원한 MPDU 수가 spark3 실측과 거의 일치 |

- 측정 조건(장소, 시각, AP, 채널, 기기)과 원자료는 `docs/resource_use.md`, `docs/live_demo.md`, `docs/monitor_mode_test.md`, `docs/b2_dataset.md`에 실행별로 있다.
- `data/measured/`의 JSON은 위 명령이 낸 결과를 그대로 저장한 것이다.

---

## 9. 주요 설정

설정은 겹쳐 쓴다. `--config`를 여러 번 주면 뒤의 파일이 앞의 값을 덮는다. 모든 수치에는 `# source:` 근거가 붙어 있고, 근거가 없으면 `TBD`다(`python -m tools.list_tbd`).

| 파일 | 용도 |
|---|---|
| `configs/default.yaml` | 기본값 전체(항상 먼저 읽힘) |
| `configs/real_dongle_v1_derived.yaml` | 보드 동글 실측 세션에서 보정한 업로드 판정(`count_rule`, `capture.ba_recon: true`) |
| `configs/rubik_live.yaml` | 라이브 캡처 전달 지연(`capture.delivery_delay_s` 50 ms, 보드 측정) |
| `configs/b2_derived.yaml` | 팀원 B2 녹화로 정한 안경 만지기 규칙 |
| `configs/camera_imx708_1080p.yaml` | 보드 CSI 카메라 모드 |
| `configs/seat_full_frame.yaml`, `configs/seat_kaist_desk.yaml` | 한 명 시험용 좌석 |
| `configs/fusion_trial_window.yaml` | 시험용 임시 fusion 창(3초) |
| `configs/example_site.yaml` | 사이트 설정 틀(동글, 채널, 팀 MAC) |
| `configs/demo_site_anon.yaml` | 익명화된 캡처 재생용 allowlist |
| `configs/ba_recon_no_stale.yaml` | "오래된 순번" 규칙 이전에 녹화한 라이브 세션을 그때와 같게 재생 |
| `configs/netsim_v1_derived.yaml`, `configs/examcheat.yaml` | 합성 데이터 보정값, ExamCheat B1 임계값(개발 단계) |

| 키 | 값 | 뜻 |
|---|---|---|
| `net_event.detector` | `count_rule` | MPDU 수 기반 업로드 판정(`rule`, `window_model`과 같은 인터페이스) |
| `net_event.count_rule.min_up_mpdus` / `min_up_share` | 90 / 0.592 | 묶음 안의 올린 MPDU 수와 올린 쪽 비율 기준 |
| `net_event.rule.burst_gap_s` | 0.1056 s | 묶음을 나누는 간격 |
| `capture.ba_recon_stale_s` | = burst_gap_s | 오래된 BlockAck 순번을 빼는 규칙 |
| `vision.pose.backend` | `qnn` | NPU(실패 시 ONNX CPU) |
| `vision.action` (B2) | 손목–코 거리 < 0.948, 손목 높이 > −0.623 (어깨 폭 단위), 최소 1.0 s, 끊김 0.113 s | `configs/b2_derived.yaml` |
| `vision.seats` | 다각형 또는 `auto` | `auto`: 처음 `vision.seat_init.seconds`(1.0 s)에서 자동 설정 |
| `fusion.pre_s` / `post_s` | TBD | 업로드와 행동을 짝지을 시간 창 |
| `fusion.evidence.alpha` | TBD(데모 0.05) | 좌석 특정 유의수준(시험 전체의 오지목 확률 상한) |

---

## 10. 코드 구조

| 폴더 | 내용 | 주요 파일 |
|---|---|---|
| `capture/` | monitor mode 설정, live sniffer(tcpdump + BPF MAC 필터), pcap 입출력, 802.11 파싱, BlockAck 복원 | `sniffer.py`, `ba_recon.py`, `dot11.py`, `macfilter.py`, `monitor_setup.py` |
| `net_event/` | feature, 판정기 3종(`RuleDetector`, `CountRuleDetector`, `WindowModelDetector`), 보정, 평가 | `detector.py`, `calibrate.py`, `evaluate.py` |
| `vision/` | 카메라, 자세(QNN HTP / ONNX), 좌석 매핑과 자동 설정, 행동 규칙 | `pipeline.py`, `backends.py`, `pose.py`, `seat_init.py`, `seats.py`, `action.py`, `native/qnn_runner.cpp` |
| `fusion/` | time-window fusion, 좌석 증거 누적 | `time_window.py`, `seat_evidence.py` |
| `demo/` | 라이브 실행, 영상 overlay 화면, 브라우저 화면 | `live.py`, `view.py`, `web.py`, `web/index.html` |
| `replay/` | 오프라인 전체 재생 | `run.py` |
| `common/` | 공통 event 타입, 설정 로더(TBD 검사), 지연 기록 | `events.py`, `config.py`, `profiling.py` |
| `synth/` | 명세 기반 802.11 + TCP 시뮬레이터, 합성 keypoint(개발 단계, 실측 전 검증) | `netsim/` |
| `datasets/` | ExamCheat-MultiV index | `examcheat.py` |
| `tools/` | 데모 입력 생성, 실측 세션, 측정(자원, 지연, 시계), 분석, 익명화 | `make_exam_demo.py`, `live_session.sh`, `resource_monitor.py`, `b2_eval.py`, `anonymize_run.py` |
| `drivers/` | RTL8192EU vendor 드라이버 진단용 패치 | `rtl8192eu_monitor_meta.patch` |
| `tests/` | 하드웨어 없이 도는 단위·통합 테스트 | |
| `docs/` | 실험별 기록과 근거 | |

### 외부 코드와 모델, 팀이 구현한 부분
| 외부 요소 | 출처·라이선스 | 팀이 한 일 |
|---|---|---|
| YOLOv8n-pose | Ultralytics 8.3.40, AGPL-3.0 | ONNX export, QAIRT w8a16 채널별 양자화와 보드 비교, 전처리·후처리 재구현(`vision/pose.py`, Ultralytics 코드와 출력 일치 확인) |
| QAIRT SDK / runtime 2.46 | Qualcomm | 변환·양자화 설정, context binary 생성 |
| `qnn_runner.cpp` | 팀원의 이전 프로젝트(sd-moe) 상주형 runner | 그대로 사용. Python 쪽 공유 메모리 연동(`vision/backends.py`)은 새로 작성 |
| rtl8192eu vendor 드라이버 | `Mange/rtl8192eu-linux-driver` (GPL-2.0) | monitor 메타데이터 진단 패치(`drivers/`) |
| ExamCheat-MultiV | CC BY-SA 4.0 | B1 분석과 양자화 보정 프레임으로만 사용 |
| Lumos (USENIX Security 2022) | 논문 | `net_event` multi-timescale window가 Algorithm 1을 따름 |
| numpy, OpenCV, ONNX Runtime, PyYAML | 각 라이선스 | 라이브러리로 사용 |

그 밖의 코드(캡처·BlockAck 복원, 업로드 판정과 보정, 좌석 자동 설정, B2 규칙과 평가, fusion과 좌석 증거, 라이브·재생 파이프라인, 화면, 측정 도구, 시뮬레이터)는 팀이 작성했다.

---

## 11. 알려진 한계와 문제 해결

### 동작 조건
- 범위는 **일반 업로드**다. 부정행위 기기가 다른 통신 없이 사진(1080p 이상)을 올리는 경우만 잡는다.
  - 같은 기기가 브라우징·다운로드를 하며 올리는 업로드는 범위 밖이다(보드 동글로 0/8). 동글이 데이터를 복호하지 못해 크기를 모르기 때문이다.
- Wi-Fi 2.4 GHz 한 채널만 듣는다. 5/6 GHz, LTE, Bluetooth는 보지 못한다(`docs/deployment_extensions.md`).
- 동글(RTL8192EU)은 LDPC 복호기가 없어 다른 기기의 HT 데이터 프레임을 받지 못한다. 그래서 legacy 속도로 오가는 BlockAck의 순번으로 MPDU 수를 복원한다.
  - AP가 BlockAck를 legacy 속도로 보내지 않으면 동작하지 않는다. 아이폰 핫스팟(802.11ax)에서는 BlockAck를 하나도 받지 못했다.
- B2 규칙은 정면 카메라 녹화로 맞췄다. 팔꿈치와 손목이 보여야 하고, 턱 괴기·입 만지기와는 구분하지 못한다. 낮은 각도의 라이브 시도에서는 20회 중 12회를 감지했다.
- 아직 측정하지 않은 값(TBD): `fusion.pre_s`/`post_s`, 카메라 지연(`vision.camera.pipeline_delay_s`, 참고값 0.17–0.21 s), 네트워크 + 카메라 동시 자원 사용량, 전력(외부 USB-C PD 측정기 필요).

### 문제 해결
| 증상 | 원인 | 해결 |
|---|---|---|
| `TBDError: <key>` | 근거가 없는 파라미터가 필요한 경로 | 해당 값을 측정해 설정에 넣거나, 데모라면 그 데모의 `session.yaml`을 `--config`로 준다 |
| 로그에 `onnx-cpu`로 넘어감 | `models/pose_htp.bin` 또는 `vision/native/qnn_runner`가 없음, runtime 버전 불일치 | 4.4의 context binary 생성과 runner 빌드를 보드에서 다시 한다 |
| 카메라가 열리지 않음 | 센서가 cam-server 시작 때 인식되지 않음(케이블 헐거움) | 케이블과 래치를 확인하고 `sudo systemctl restart --no-block cam-server`. `journalctl -u cam-server`에서 `Probe success` 확인 |
| 영상이 가로로 세 번 반복되고 사람이 검출되지 않음 | 하드웨어 `qtivtransform`의 BGR 출력을 OpenCV가 잘못 읽음 | `configs/camera_imx708_1080p.yaml`처럼 `videoconvert` 사용 |
| 약 2.9초마다 프레임이 빠져 B2가 끊김 | 기본 `frc-mode=frame-skip` | `frc-mode=capture-request` |
| 1080p 30 fps가 안 됨 | 이 드라이버는 1080p에서 14/1까지만 받음 | 14/1 사용(실제 14.37 fps). B2는 1초 이상 동작이라 충분하다 |
| 카메라 해제 뒤 print가 사라짐 | Qualcomm 카메라 소스가 해제 때 stdout(fd 1)을 닫음 | `LiveCamera.close()`가 fd를 보존·복구한다(최신 코드) |
| `set type monitor` → `Operation not permitted (-1)` | 동글 드라이버 상태 | `sudo rmmod 8192eu; sudo insmod ~/drivers/rtl8192eu-eg/8192eu.ko` |
| 업로드가 하나도 감지되지 않음 | AP 채널이 바뀜, 설정 채널 불일치 | `iw dev wlan0 link`의 freq와 `capture.channel` 비교. `live_session.sh`가 먼저 확인한다 |
| wlan0은 연결됐는데 트래픽이 없음 | 연결 상태 오류(게이트웨이 ARP 무응답) | `nmcli connection up <SSID> ifname wlan0` |
| 업로드가 없는데 업로드 event가 생김 | 화면·SSH 트래픽이 wlan0으로 나감 | 기본 경로를 유선으로 둔다. 스크립트는 기본 경로가 wlan0이면 시작하지 않는다 |
| `MAC allowlist is empty: refusing to capture/read ...` | `capture.allowed_macs`가 비어 있음 | 사이트 설정에 팀 기기 MAC을 넣는다 |
| 익명화된 캡처에서 event가 0건 | 실제 MAC 사이트 설정으로 재생 | `configs/demo_site_anon.yaml` 사용 |
| `pytest`에서 1개 skip | ExamCheat 데이터셋 없음 | 정상. 받으려면 `docs/phase1_data_survey.md` |
