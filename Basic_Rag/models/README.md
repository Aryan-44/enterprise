# OCR model

`en_PP-OCRv4_rec_mobile.onnx` is PaddleOCR's English text-recognition model
(PP-OCRv4, mobile) converted to ONNX by the RapidOCR project. It is used by
`Basic_Rag/ocr.py` to read scanned PDF pages.

- Source: https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/onnx/PP-OCRv4/rec/en_PP-OCRv4_rec_mobile.onnx
- SHA-256: `e8770c967605983d1570cdf5352041dfb68fa0c21664f49f47b155abd3e0e318`
- License: Apache License 2.0 (PaddleOCR, https://github.com/PaddlePaddle/PaddleOCR;
  RapidOCR, https://github.com/RapidAI/RapidOCR)

It is kept here because RapidOCR does not ship it and its only download source was
unreliable from the hosting network. If the file is missing, `ocr.py` downloads it
into `data/models/`, and if that fails it falls back to RapidOCR's bundled model.
