# Paper Image Extractor

用于从可解析的学术 PDF 中提取图片与表格，并将题注纳入输出图像。当前实现支持英文图题、英文表题及带英文对照题注的中文论文。

## 功能

- 根据图题与表题识别图表编号。
- 针对单栏、双栏和并排图表限制裁剪区域。
- 合并表格分段线条，并排除远离表格的脚注线与正文分隔线。
- 补全与图形顶部相交的短标题或公式文本。

## 环境

建议使用 Python 3.9 或更高版本。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

## 使用方法

```powershell
.\.venv\Scripts\python.exe .\main.py INPUT_PDF OUTPUT_DIR FORMAT [QUALITY]
```

参数说明：

- `INPUT_PDF`：输入 PDF 文件。
- `OUTPUT_DIR`：输出目录。
- `FORMAT`：输出格式，例如 `png`、`jpg` 或 `jpeg`。
- `QUALITY`：可选质量参数，范围为 1–100，默认值为 95。

示例：

```powershell
.\.venv\Scripts\python.exe .\main.py .\paper.pdf .\output png
```

程序采用 300 DPI 渲染，输出文件依照 `Figure_1.png`、`Table_1.png` 等形式命名。同一编号仅保留首次识别结果。

## 适用范围

本工具依赖 PDF 的文本块、图像对象和矢量绘图信息。扫描型 PDF、无可解析题注、跨页表格或特殊期刊版式可能需要增加 OCR 或专用规则。

代码改编自 [Gerry-007-X-Man/pdf_picture_extraction](https://github.com/Gerry-007-X-Man/pdf_picture_extraction)。
