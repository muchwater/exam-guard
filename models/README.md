# models/

| File | What | Where it comes from |
|---|---|---|
| `pose.onnx` | YOLOv8n-pose (Ultralytics 8.3.40, COCO-pose, AGPL-3.0), input `images` 1x3x640x640, output `output0` 1x56x8400. CPU fallback and the source of the DLC | `yolo export model=yolov8n-pose.pt format=onnx imgsz=640` |
| `pose_w8a16pc.dlc` | QAIRT 2.46 DLC, weights 8 bit per-channel, activations 16 bit: the deployed NPU model | `qairt-converter` + `qairt-quantizer` (docs/setup_and_execution_manual.md 4.3) |
| `pose_htp.bin` | HTP context binary for the Rubik Pi 3 (QCS6490, HTP v68), loaded by `vision/native/qnn_runner` | built on the board from `pose_w8a16pc.dlc` with `qnn-context-binary-generator` (manual 4.4); tied to the board's QAIRT runtime build |

The binaries are not in git (`.gitignore`); the submission ships them. Other quantization variants (fp32 DLC, w8a16
per-tensor, w8a8) are in the supporting materials (`model_variants/`), used only for the comparison in
`data/measured/pose_backend_compare.json`.
