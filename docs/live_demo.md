# 라이브 데모: 보드 동글로 실시간 업로드 감지 + 브라우저 화면 (2026-12-03)

## 요약
- 보드에 꽂은 동글(RTL8192EU)이 우리 기기의 BlockAck를 듣고, 업로드를 실시간으로 판정한다. 결과는 브라우저 화면으로 본다.
- 흐름: 동글 monitor 캡처 → BlockAck로 MPDU 수 복원(스트리밍) → `count_rule` → 브라우저(Server-Sent Events).
- 원격 클라이언트는 SSH 터널이나 tailnet으로 보드의 페이지를 연다. 인터넷 없이도 동작한다(외부 라이브러리 없음).
- 라이브 결과는 같은 녹화(`capture.pcap`)를 `replay.run`으로 다시 돌린 결과와 event 단위로 같다(아래 "결과").

## 실행

### 1. 보드 혼자 시험 (보드가 업로드 기기)
```bash
bash tools/live_session.sh live_demo demo 1 <보드 유선 인터페이스>       # 약 2분: 업로드 3회와 페이지 로드 3회
bash tools/live_session.sh live_calib calib 3 <보드 유선 인터페이스>     # 약 16분: 업로드 24회와 배경 트래픽
```
- 시작하기 전에 두 가지를 확인한다.
  - 보드 wlan0이 AP와 같은 채널에 붙어 있는가: `configs/site_rubik.yaml`의 `capture.channel`과 비교한다.
  - wlan0으로 실제 트래픽이 지나가는가: 게이트웨이에 ping을 보낸다.
- `demo.live`가 동글을 monitor 모드로 바꾸고, 끝나면 managed로 되돌린다.
- 보드가 `tools.ota_session` 계획대로 JPEG을 올린다. 업로드 서버는 보드 유선 포트의 netns에 있다(`tools/ota_netns.sh`).
- 정답 레이블은 `data/runs/<이름>/session/`에 남는다. 보드 시계 하나만 쓰므로 시계 보정이 필요 없다.

### 2. 다른 팀 기기로 시연
```bash
.venv/bin/python -m demo.live --run data/runs/<이름> --config configs/site_rubik.yaml \
    --config configs/real_dongle_v1_derived.yaml --config configs/rubik_live.yaml --monitor --no-video --web 8765
```
- `configs/site_rubik.yaml`의 `capture.allowed_macs`에 그 기기의 MAC을 넣는다. `capture.channel`은 그 기기가 붙은 AP의 채널로 맞춘다.
- **확인하지 않은 조건 (TBD):** 이 방법은 다음 두 조건에서만 동작한다. 지금까지는 보드 wlan0(AP6256)과 inalab AP 조합에서만 확인했다.
  - AP가 BlockAck를 legacy 속도로 보내야 한다.
  - 기기가 A-MPDU를 써야 한다.
- 카메라를 붙이면 `vision.camera.source`를 설정하고 `--no-video`를 뺀다.
  - 이때 alert를 내려면 `fusion.pre_s`/`post_s`(TBD)가 필요하다.
  - 화면에는 자세와 좌석을 그린 카메라 영상(`/video.mjpg`)이 함께 나온다.

### 3. 원격 화면
| 방법 | 보드 쪽 | 클라이언트 쪽 |
|---|---|---|
| SSH 터널 (기본) | `--web 8765` (127.0.0.1에만 열림) | `ssh -N -L 8765:127.0.0.1:8765 rubik` 후 http://localhost:8765 |
| tailnet | `--web <보드 tailscale 주소>:8765` | 같은 tailnet 기기에서 http://<보드 tailscale 주소>:8765 |
| 같은 LAN | `--web 0.0.0.0:8765` | http://<보드 주소>:8765. LAN의 누구나 볼 수 있다 |

- 현장 네트워크가 안 될 때는 녹화본으로 같은 화면을 띄운다:
  `python -m replay.run --pcap data/runs/<이름>/capture.pcap --out /tmp/r --config ... --speed 1 --web 8765`
- 페이지는 읽기 전용이다. 입력을 받거나 보드를 조작하는 기능은 없다.

## 화면
| 영역 | 보여 주는 것 |
|---|---|
| 배너 | 업로드를 판정하면 4초 동안 표시한다(시각, 올린 MPDU 수, 비율) |
| 숫자 4개 | 감지 수, 받은 프레임/s(우리 기기만), 복원한 MPDU/s(↑/↓), 감지 지연(업로드 끝 → 판정, 중앙값) |
| 최근 30초 트래픽 | 0.1초마다 MPDU 수. 위는 올림, 아래는 내려받음. 업로드 판정은 파란 띠, 아직 판정하지 않은 묶음은 점선 |
| 최근 판정 | 마지막 묶음의 두 기준. 올린 MPDU 수(기준 90)와 올린 쪽 비율(기준 0.59)을 막대로 보여 준다. 업로드 판정은 5초간 유지한다 |
| 모든 트래픽 묶음 | 묶음마다 점 하나: x는 올린 MPDU 수(로그), y는 비율. 판정 영역을 칠했다 |
| 감지 기록 | 시각, 길이, ↑/↓ MPDU, 비율, 감지 지연 |

- **개인정보:** 페이지로는 개수, 판정, event만 나간다. 기기는 "기기 1"처럼 별칭으로만 보이고 MAC, 주소, payload는 보내지 않는다(`tests/test_live_web.py`).
- 0.1초 bin, 30초 폭, 0.25초 갱신, 5초 유지 같은 화면 상수는 표시에만 쓴다. 판정에는 영향이 없다(`demo/web.py`, `demo/web/index.html` 상단).
- 밝은 테마와 어두운 테마를 지원하고, 휴대폰 폭에서도 볼 수 있다. 색은 dataviz 기본 팔레트를 쓴다.

## 시간 처리 (라이브 = replay)
1. `tcpdump --immediate-mode -U`가 프레임을 바로 넘긴다. 이 옵션이 없으면 libpcap이 버퍼 블록이 찰 때까지 최대 1초쯤 모아서 넘긴다.
2. sniffer thread는 `(캡처 시각, 바이트, 도착 시각)`을 queue에 넣는다. `capture.pcap`에는 복원 전 원본 프레임이 저장된다.
3. `LiveFeed`(`capture/sniffer.py`)가 시각을 확정한다.
   - 확정 시각 = 지금 − `capture.delivery_delay_s` − `PPDU_MAX_S`(5.484 ms).
   - `StreamReconstructor`(`capture/ba_recon.py`)는 BlockAck보다 최대 `PPDU_MAX_S` 앞에 가짜 프레임을 놓는다. 그래서 확정 시각까지의 프레임만 시간순으로 내보낸다.
4. 파이프라인은 확정된 패킷과 카메라 프레임을 시각 순서로 합쳐 처리한다. `Pipeline.advance(확정 시각)`은 공중이 조용할 때 묶음을 닫는다.
5. 그래서 detector가 보는 순서는 `replay.run`이 같은 pcap에서 보는 순서와 같다. `capture.ba_recon`이 켜져 있으면 replay도 읽으면서 같은 방식으로 복원한다.
   - 이미 복원된 `recon.pcap`은 그대로 통과한다.
- 감지 지연은 네 가지의 합이다: 묶음 간격 `burst_gap_s`(106 ms), `delivery_delay_s`(50 ms), `PPDU_MAX_S`, 루프 주기(최대 20 ms).
- `delivery_delay_s` 근거(`configs/rubik_live.yaml`):

| 측정 | 프레임 | p50 | p99 | 최대 |
|---|---|---|---|---|
| `capture.sniffer` 단독 | 1,312 | 0.67 ms | 2.9 ms | 3.8 ms |
| `demo.live` 안 (`live_demo1`) | 1,718 | 1.1 ms | 24.7 ms | 36.5 ms |

  - 라이브에서는 파이프라인이 버스트를 처리하는 동안 sniffer thread가 GIL을 기다려서 지연이 커진다. 그래서 50 ms로 정했다.
  - 매 실행의 `live_stats.json`에 도착 지연과 `late`(이미 확정된 시각보다 늦게 온 프레임 수, 0이어야 함)가 남는다.

## 결과 (2026-12-03, 보드 wlan0 → inalab 채널 10, 보드 동글)
| 실행 | 계획 | 업로드 | 감지 | 오탐 | 배경 트래픽 | 라이브 = replay | 감지 지연 (중앙값/최대) | 도착 지연 최대 | 늦은 프레임 |
|---|---|---|---|---|---|---|---|---|---|
| `live_demo1` | `demo` (약 2분) | 3 | **3** | **0** | 페이지 로드 3 | 3/3 같음 | 140 / 140 ms¹ | 36.5 ms | 0 |
| `live_calib3` | `calib` seed 3 (약 16분) | 24 | **24** | **0** | 페이지 로드 20, ping 패턴 8, 대기 5 | 24/24 같음 | 168 / 181 ms | 42.4 ms | 0 |

¹ `delivery_delay_s` 10 ms로 돌렸다. 그 뒤 50 ms로 올렸다.

- `live_calib3`는 보정에 쓰지 않은 새 seed로 녹화했다. 보정값(`configs/real_dongle_v1_derived.yaml`, 세션 1에서 보정)은 그대로 썼다.
  - 평가: `net_event.evaluate`(recall 1.000, precision 1.000, 오탐 0/h, `data/runs/live_calib3/eval_count_rule.json`, git 제외).
  - 이전 세션 단위 교차평가는 46/48, 오탐 32분에 1건이었다(`docs/monitor_mode_test.md`). 이번 결과도 그 범위 안이다.
- 라이브 = replay: 각 event의 시작·끝 시각(µs)과 MPDU 수가 녹화본 `capture.pcap`을 `replay.run`으로 다시 돌린 결과와 같다.
- `live_demo1`의 VGA 업로드는 올린 MPDU가 92개로 기준 90에 가까웠다. 가장 작은 사진이 놓칠 수 있는 지점이다(교차평가에서 놓친 2회도 VGA).

## 시연 전 점검 (2026-12-03에 겪은 것)
- **AP 채널이 바뀐다.** inalab이 채널 2에서 10으로 옮겨 갔다. `tools/live_session.sh`는 wlan0 주파수와 설정 채널을 비교해서 다르면 멈춘다.
- **wlan0이 붙어 있는데 트래픽이 지나가지 않을 수 있다.** 연결은 살아 있다고 나왔지만 게이트웨이 ARP에 응답이 없었다. 그동안 동글에는 우리 기기 프레임이 45초에 2개만 잡혔다.
  - `nmcli connection up inalab ifname wlan0`로 다시 연결하니 해결됐다. `tools/live_session.sh`는 시작 전에 wlan0으로 게이트웨이 ping을 보내 확인한다.
- **동글은 2.4 GHz만 받는다.** 보드의 inalab 프로필을 `802-11-wireless.band bg`로 고정했다. AP가 같은 이름으로 5 GHz도 낸다.
- 카메라는 아직 연결하지 않았다. 라이브는 네트워크만 돌린다(`--no-video`).
