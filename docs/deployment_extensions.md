# 배포 확장 방향 (2026-12-04)

## 전제
- 시나리오: 시험 주관 기관(정부)이 법적 권한을 갖고 공인시험장을 감시한다. 이 문서는 그 전제에서 데모를 실제 배포로 넓히는 설계를 검토한다.
- 우리 실험은 이 전제와 상관없이 처음 원칙을 따른다. 팀 기기의 트래픽만 수집하고, 다른 프레임은 수집 단계에서 버린다(README "범위").
- 데모(12/8–12/15) 범위는 그대로다: Wi-Fi 2.4 GHz, 동글 1개, 팀 기기 MAC 필터. 아래 내용은 모두 확장이고, 직접 시험하지 않았다.

## 1. 구조: 센서만 바꿔 끼운다
```
센서 ──▶ PacketRecord (프레임 하나씩) ──▶ NetDetector.update/advance ──▶ NetEvent ("언제")
                                                                                     │
카메라 ──▶ 자세·좌석 ("누가") ─────────────────────────────────────────────────────▶ fusion ──▶ alert
```
- 센서에 따라 달라지는 부분은 "공중의 신호를 기기별·방향별 데이터 단위의 시각 열로 바꾸는 단계"뿐이다.
  - `PacketRecord`(`common/events.py`)는 802.11 프레임 하나의 헤더 정보다: 시각, 길이, 종류, 송수신 주소(addr1/addr2), DS 비트.
  - `count_rule`은 이 중 기기와 방향별 프레임 수만 쓴다.
  - Wi-Fi에서는 BlockAck로 MPDU를 복원해 이 레코드를 만든다(`capture/ba_recon.py`).
  - 그 뒤의 묶음 분할, 판정(`net_event/detector.py`), 카메라와의 결합(`fusion`)은 센서와 상관없이 같은 코드를 쓴다.
- 다만 판정 기준값은 센서마다 다시 정해야 한다.
  - `count_rule`의 90 MPDU, 비율 0.59, 묶음 간격 106 ms는 보드와 spark3의 2.4 GHz 측정으로 정했다.
  - 다른 센서에서 이 값을 그대로 쓸 수 있는지는 TBD다.

## 2. Wi-Fi 5 GHz, 6 GHz, 여러 채널
지금 동글(RTL8192EU)은 2.4 GHz만 받는다. 요즘 휴대폰과 AP는 5 GHz를 많이 쓴다.

| 필요한 것 | 내용 | 상태 |
|---|---|---|
| 5/6 GHz monitor 동글 | 해당 대역에서 monitor 모드를 지원하는 칩과 드라이버. 6 GHz monitor를 지원하는 Linux 드라이버는 많지 않다 | 후보 선정 TBD |
| 채널 수만큼의 동글 | 동글 하나는 한 채널만 듣는다. 채널을 번갈아 들으면 그동안 다른 채널의 BlockAck를 놓친다 | 시험장 AP 채널 조사 필요 |
| 채널 변경 대응 | AP는 채널을 옮긴다. inalab도 2번에서 10번으로 옮겼다(`docs/live_demo.md`) | 지금은 시작 전 점검만 함 |
| 넓은 채널 | 5 GHz는 80–160 MHz를 많이 쓴다. 20 MHz 동글이 BlockAck를 받는지 확인해야 한다 | spark3의 40 MHz 연결에서는 받았다. 80/160 MHz는 확인 안 됨 |
| legacy 속도의 BlockAck | 동글이 HE/EHT 데이터를 못 풀어도 되는 근거다 | inalab AP와 spark3(Wi-Fi 7)에서 확인. 다른 AP는 확인 안 됨 |
| 판정 기준 | MPDU 수는 전송 속도가 아니라 사진 크기로 정해지므로 비슷할 것으로 본다 | 측정 안 함 |
| 보드에 동글 여러 개 | USB 포트, 전력, CPU | 확인 안 됨 |

## 3. 휴대폰 데이터 (LTE/5G)
Wi-Fi 장비를 늘려도 보이지 않는다. 수신 장비가 SDR로 바뀐다. 그래도 데이터 양을 세는 원리는 같다.

- **원리:** Wi-Fi에서는 데이터가 암호화돼 있어도 BlockAck가 평문이라 데이터 양을 셀 수 있었다. LTE/5G에서도 기지국이 단말마다 보내는 배정 정보(DCI)가 암호화되지 않는다. DCI는 단말이 이번에 몇 바이트를 올리고 내릴지 알려 준다.
- **선행 도구:**
  - [LTESniffer](https://github.com/SysSec-KAIST/LTESniffer) (Hoang et al., KAIST, ACM WiSec 2023)
    - 동작: PDCCH를 풀어 셀 안 모든 활성 단말의 DCI와 RNTI를 얻는다. 이를 이용해 하향(PDSCH)과 상향(PUSCH) 트래픽을 복원한다.
    - 제약: FDD만 지원한다. 상향을 들으려면 USRP B210 두 대와 GPSDO, 또는 USRP X310이 필요하다.
  - [NR-Scope](https://collaborate.princeton.edu/en/publications/nr-scope-a-practical-5g-standalone-telemetry-tool/) (Princeton, CoNEXT '24)
    - 동작: 5G SA 기지국의 상향·하향 DCI를 실시간으로 푼다. 단말별 처리량 추정 오차가 0.1% 미만이라고 보고했다.
    - 운영자나 단말의 협조 없이 동작한다.
- **우리 코드와 연결:** DCI에서 얻은 배정(시각, RNTI, 방향, 바이트)을 판정기 입력으로 바꾸는 어댑터가 필요하다.
  - 배정 하나를 `PacketRecord` 하나로 넘기는 방법: RNTI를 주소 칸에 넣고, 방향은 DS 비트로 나타낸다.
  - 배정 하나의 크기(TBS, 3GPP TS 36.213 7.1.7)는 무선 상태와 대역폭에 따라 크게 달라진다. 그래서 바이트로 가중해 세도록 `count_rule`을 고쳐야 할 수 있다.
  - 어느 쪽이든 단위가 바뀌므로 기준값은 새로 보정해야 한다(TBD).

| | Wi-Fi (지금) | LTE/5G |
|---|---|---|
| 수신 장비 | USB 동글 | SDR (위 사양) |
| 처리 장치 | Rubik Pi | srsRAN 기반이라 보드에서 실시간으로 돌릴 수 있을지 확인 필요 |
| 대상 | AP 채널 몇 개 | 통신사 3곳 × 주파수 여러 개. 반송파마다 수신기가 필요 |
| 범위 | 시험장 크기 | 셀이 수백 m라 시험장 밖 단말도 섞인다. 수신 세기로 가까운 단말만 골라야 한다(확인 안 됨) |
| 5G | — | NR-Scope는 SA 기지국 대상. NSA에서는 확인되지 않았다 |
| 식별자 | MAC (무작위일 수 있음) | RNTI (다시 접속할 때마다 바뀜) |

- **다른 길:** 주관 기관이 통신사에서 시험장 담당 셀의 단말별 트래픽을 받는 방법도 있다. 이 경우 센서가 필요 없다. 다만 기기 위에서 돌리는 AI라는 이 프로젝트의 범위 밖이다.

## 4. 장비로 해결되지 않는 것: "누가"
- 트래픽 센서는 "언제, 얼마나"만 안다. Wi-Fi의 MAC 주소는 네트워크마다 무작위일 수 있고, LTE/5G의 RNTI는 다시 접속할 때마다 바뀐다.
- 그래서 어느 센서를 쓰든 "누가"는 카메라의 자세·좌석으로 정한다. 지금 구조가 그대로 통한다.
- 단말 위치를 신호 세기로 좁히는 방법(동글이나 SDR 여러 대)은 확인하지 않았다.

## 5. Bluetooth
- 기기가 Bluetooth로 휴대폰에 넘기고 휴대폰이 Wi-Fi나 셀룰러로 올리면, 마지막 업로드는 위 2–3의 센서가 본다.
- Bluetooth로만 시험장 밖에 보내는 경우는 다루지 않는다.

## 출처
- LTESniffer: https://github.com/SysSec-KAIST/LTESniffer
  - 논문 페이지: https://yongdaek.github.io/publications/ltesniffer-an-open-source-lte-downlink-uplink-eavesdropper
- NR-Scope: https://collaborate.princeton.edu/en/publications/nr-scope-a-practical-5g-standalone-telemetry-tool/
  - 코드: https://github.com/PrincetonUniversity/NR-Scope
