import fitz  # PyMuPDF
import os
import re
import argparse
from PIL import Image

parser = argparse.ArgumentParser(description="终极多模态 PDF 图表提取器 V3：原版修复版（保图注 + 绝对方向锁 + 左右隔离墙）")
parser.add_argument("input_file", help="输入的 PDF 文件路径")
parser.add_argument("output_dir", help="图片输出的目录路径")
parser.add_argument("img_format", help="图片保存格式 (例如: png, jpg, jpeg)")
parser.add_argument("img_quality", type=int, nargs="?", default=95, help="图片保存质量 (1-100，默认 95)")
args = parser.parse_args()

if not 1 <= args.img_quality <= 100:
    parser.error("img_quality 必须位于 1 到 100 之间")

PDF_PATH = args.input_file
OUTPUT_IMAGES_DIR = args.output_dir
IMAGE_FORMAT = args.img_format.lower()
IMAGE_QUALITY = args.img_quality

def sanitize_filename(text):
    text = text.replace('\n', ' ').strip()
    invalid_chars = '<>:"/\\|?*'
    for char in invalid_chars:
        text = text.replace(char, '')
    return ' '.join(text.split())


def horizontal_overlap_ratio(a, b):
    overlap = max(0, min(a.x1, b.x1) - max(a.x0, b.x0))
    return overlap / max(1, min(a.width, b.width))


def merge_horizontal_rules(rects, page_w):
    """Merge adjacent PDF drawing segments that form one table rule."""
    bands = []
    max_horizontal_gap = page_w * 0.035

    for rect in sorted(rects, key=lambda r: ((r.y0 + r.y1) / 2, r.x0)):
        center_y = (rect.y0 + rect.y1) / 2
        matching_band = None
        for band in reversed(bands):
            band_center_y = (band.y0 + band.y1) / 2
            if center_y - band_center_y > 2:
                break
            if abs(center_y - band_center_y) <= 2 and rect.x0 <= band.x1 + max_horizontal_gap:
                matching_band = band
                break

        if matching_band is None:
            bands.append(fitz.Rect(rect))
        else:
            matching_band.x0 = min(matching_band.x0, rect.x0)
            matching_band.y0 = min(matching_band.y0, rect.y0)
            matching_band.x1 = max(matching_band.x1, rect.x1)
            matching_band.y1 = max(matching_band.y1, rect.y1)

    return bands


def find_table_visuals(drawing_rects, image_rects, cap_bbox,
                       column_left, column_right, page_w, page_h):
    """Locate the ruled area immediately associated with a table caption."""
    horizontal_rules = [
        r for r in drawing_rects
        if column_left <= (r.x0 + r.x1) / 2 <= column_right
        and r.y0 >= cap_bbox.y1 - 2
        and r.width > 5
        and r.height <= 3
    ]
    rule_bands = merge_horizontal_rules(horizontal_rules, page_w)

    # The widest early rule normally represents the table's outer width.
    # Later rules must remain comparable in width and horizontal alignment;
    # this rejects distant footnote and section rules.
    near_rules = [
        r for r in rule_bands
        if r.y0 <= cap_bbox.y1 + max(60, page_h * 0.1)
    ]
    anchor = max(near_rules or rule_bands, key=lambda r: r.width, default=None)
    if anchor is not None:
        aligned_rules = [
            r for r in rule_bands
            if r.width >= anchor.width * 0.45
            and horizontal_overlap_ratio(r, anchor) >= 0.5
        ]
        if aligned_rules:
            table_cluster = [aligned_rules[0]]
            max_vertical_gap = page_h * 0.2
            for rule in aligned_rules[1:]:
                if rule.y0 - table_cluster[-1].y1 > max_vertical_gap:
                    break
                table_cluster.append(rule)
            return table_cluster

    # Some PDFs store a table as one raster object and expose no rules.
    eligible_images = [
        r for r in image_rects
        if column_left <= (r.x0 + r.x1) / 2 <= column_right
        and r.y0 >= cap_bbox.y1 - 2
        and r.y0 <= cap_bbox.y1 + page_h * 0.2
    ]
    if eligible_images:
        return [min(eligible_images, key=lambda r: r.y0)]

    return []


def include_top_text_block(blocks, visual_top, visual_left, visual_right, caption_top):
    """Avoid cutting a short title block that overlaps a figure's top edge."""
    adjusted_top = visual_top
    for block in blocks:
        text = " ".join(block[4].split())
        if not text:
            continue
        rect = fitz.Rect(block[:4])
        overlap_x = max(0, min(visual_right, rect.x1) - max(visual_left, rect.x0))
        if (rect.y0 < visual_top < rect.y1
                and rect.y1 <= caption_top
                and rect.height <= 36
                and len(text) <= 80
                and overlap_x >= (visual_right - visual_left) * 0.25):
            adjusted_top = min(adjusted_top, rect.y0)
    return adjusted_top


def visual_rects_connected(a, b, max_horizontal_gap=35,
                           max_vertical_gap=12):
    """Return whether two visual objects belong to one compound figure."""
    overlap_x = max(0, min(a.x1, b.x1) - max(a.x0, b.x0))
    overlap_y = max(0, min(a.y1, b.y1) - max(a.y0, b.y0))
    gap_x = max(0, max(a.x0, b.x0) - min(a.x1, b.x1))
    gap_y = max(0, max(a.y0, b.y0) - min(a.y1, b.y1))
    overlap_x_ratio = overlap_x / max(1, min(a.width, b.width))
    overlap_y_ratio = overlap_y / max(1, min(a.height, b.height))

    horizontally_adjacent = (
        gap_x <= max_horizontal_gap and overlap_y_ratio >= 0.2
    )
    vertically_adjacent = (
        gap_y <= max_vertical_gap and overlap_x_ratio >= 0.2
    )
    nearly_touching = gap_x <= 4 and gap_y <= 4
    return horizontally_adjacent or vertically_adjacent or nearly_touching


def find_figure_visuals(image_rects, drawing_rects, cap_bbox,
                        column_left, column_right, top_limit=0):
    """Locate the connected raster/vector cluster immediately above a caption."""
    candidates = [
        r for r in image_rects + drawing_rects
        if column_left <= (r.x0 + r.x1) / 2 <= column_right
        and r.y0 >= top_limit - 5
        and r.y1 <= cap_bbox.y0 + 5
    ]
    if not candidates:
        return []

    seed_index = max(range(len(candidates)), key=lambda idx: candidates[idx].y1)
    selected = {seed_index}
    queue = [seed_index]

    while queue:
        current_index = queue.pop()
        current = candidates[current_index]
        for index, rect in enumerate(candidates):
            if index in selected:
                continue
            if visual_rects_connected(current, rect):
                selected.add(index)
                queue.append(index)

    return [candidates[index] for index in sorted(selected)]


def main():
    if not os.path.exists(OUTPUT_IMAGES_DIR):
        os.makedirs(OUTPUT_IMAGES_DIR)

    print(f"📄 正在打开文件: {PDF_PATH} ...")
    document = fitz.open(PDF_PATH)
    asset_files_map = {}

    # 完全保留原版的正则匹配逻辑，这是经过验证的
    num_pattern = r"([0-9]+[a-zA-Z]?|[IVXLCDM]+)"
    punct_pattern = r"(?:\s*[:\.\|]|\s*$)"
    
    main_fig_regex = re.compile(rf"^(?:Figure|Fig\.?|FIG\.?)\s+{num_pattern}{punct_pattern}", re.IGNORECASE)
    ed_fig_regex = re.compile(rf"^(?:Extended\s+Data\s+)(?:Figure|Fig\.?|FIG\.?)\s+{num_pattern}{punct_pattern}", re.IGNORECASE)
    main_tab_regex = re.compile(rf"^(?:Table|Tab\.?|TABLE)\s+{num_pattern}{punct_pattern}", re.IGNORECASE)
    ed_tab_regex = re.compile(rf"^(?:Extended\s+Data\s+)(?:Table|Tab\.?|TABLE)\s+{num_pattern}{punct_pattern}", re.IGNORECASE)
    zh_fig_regex = re.compile(rf"^图\s*{num_pattern}(?=\s)", re.IGNORECASE)
    zh_tab_regex = re.compile(rf"^表\s*{num_pattern}(?=\s)", re.IGNORECASE)

    for page_num in range(len(document)):
        page = document.load_page(page_num)
        page_h = page.rect.height
        page_w = page.rect.width

        captions = []
        blocks = page.get_text("blocks")
        for b in blocks:
            text = b[4].strip().replace("\n", " ")
            if not text: continue

            asset_name = None
            if main_fig_regex.match(text): asset_name = f"Figure_{main_fig_regex.match(text).group(1)}"
            elif ed_fig_regex.match(text): asset_name = f"Extended_Data_Figure_{ed_fig_regex.match(text).group(1)}"
            elif main_tab_regex.match(text): asset_name = f"Table_{main_tab_regex.match(text).group(1)}"
            elif ed_tab_regex.match(text): asset_name = f"Extended_Data_Table_{ed_tab_regex.match(text).group(1)}"
            elif zh_fig_regex.match(text) and re.search(r"\bFig\.?\s*\d+", text, re.IGNORECASE):
                asset_name = f"Figure_{zh_fig_regex.match(text).group(1)}"
            elif zh_tab_regex.match(text) and re.search(r"\bTable\s*\d+", text, re.IGNORECASE):
                asset_name = f"Table_{zh_tab_regex.match(text).group(1)}"

            if asset_name and asset_name not in [c["name"] for c in captions]:
                captions.append({"name": asset_name, "bbox": fitz.Rect(b[:4])})

        captions = sorted(captions, key=lambda c: c["bbox"].y0)

        # 提取所有视觉元素（原汁原味的代码）
        visual_rects = []
        image_rects = []
        drawing_rects = []
        for d in page.get_text("dict")["blocks"]:
            if d["type"] == 1:
                rect = fitz.Rect(d["bbox"])
                image_rects.append(rect)
                visual_rects.append(rect)
        for d in page.get_drawings():
            r = fitz.Rect(d["rect"])
            if r.width < page_w * 0.95 and r.height < page_h * 0.95 and (r.width > 5 or r.height > 5):
                drawing_rects.append(r)
                visual_rects.append(r)

        completed_crops = []

        for i, cap in enumerate(captions):
            asset_name = cap["name"]
            if asset_name in asset_files_map: continue 
            cap_bbox = cap["bbox"]
            is_figure = "Figure" in asset_name
            is_table = "Table" in asset_name

            # Figure captions in journal papers are usually below their visual
            # content. Resolve the caption's column, then grow a connected
            # raster/vector cluster from the object nearest to the caption.
            # This preserves multi-panel grids and mixed vector/raster figures.
            figure_visuals = None
            if is_figure:
                page_mid = page_w / 2
                content_left = 68
                content_right = page_w - 68
                if cap_bbox.x1 < page_mid:
                    column_left, column_right = content_left, page_mid
                elif cap_bbox.x0 > page_mid:
                    column_left, column_right = page_mid, content_right
                else:
                    column_left, column_right = content_left, content_right

                cap_center = (cap_bbox.x0 + cap_bbox.x1) / 2
                top_limit = 0
                for other_cap in captions:
                    other_bbox = other_cap["bbox"]
                    other_center = (other_bbox.x0 + other_bbox.x1) / 2
                    if (other_bbox.y0 < cap_bbox.y0
                            and abs(cap_center - other_center) < page_w * 0.3):
                        top_limit = max(top_limit, other_bbox.y1)

                for previous_crop in completed_crops:
                    crop_center = (previous_crop.x0 + previous_crop.x1) / 2
                    if (previous_crop.y1 <= cap_bbox.y0
                            and abs(cap_center - crop_center) < page_w * 0.3):
                        top_limit = max(top_limit, previous_crop.y1)

                figure_visuals = find_figure_visuals(
                    image_rects,
                    drawing_rects,
                    cap_bbox,
                    column_left,
                    column_right,
                    top_limit,
                )

            # Table captions are above their ruled area.  Restrict drawing
            # elements to the caption's column and search downward, so a
            # neighboring figure or the opposite text column cannot be merged
            # into the table crop.
            table_visuals = None
            if is_table:
                page_mid = page_w / 2
                content_left = 68
                content_right = page_w - 68
                if cap_bbox.x1 < page_mid:
                    column_left, column_right = content_left, page_mid
                elif cap_bbox.x0 > page_mid:
                    column_left, column_right = page_mid, content_right
                else:
                    column_left, column_right = content_left, content_right

                table_visuals = find_table_visuals(
                    drawing_rects,
                    image_rects,
                    cap_bbox,
                    column_left,
                    column_right,
                    page_w,
                    page_h,
                )

            # ==========================================
            # 核心优化 1：基于排版常识建立“安全隔离区”
            # ==========================================
            left_x, right_x = 0, page_w
            
            # 【绝对方向锁】：图注下方是深渊，表注上方是深渊
            top_y = 0 if is_figure else cap_bbox.y0
            bottom_y = cap_bbox.y1 if is_figure else page_h

            # 其他图注构成的墙
            for other_cap in captions:
                if other_cap == cap: continue
                other_bbox = other_cap["bbox"]
                
                # 【并排隔离墙】：如果两个图注在差不多同一水平线上（解决 Fig 3 和 Fig 4 粘连）
                if abs(other_bbox.y0 - cap_bbox.y0) < 80: 
                    if other_bbox.x0 < cap_bbox.x0:
                        left_x = max(left_x, (other_bbox.x1 + cap_bbox.x0) / 2)
                    else:
                        right_x = min(right_x, (cap_bbox.x1 + other_bbox.x0) / 2)
                else:
                    # 同一栏的上下隔离墙
                    cap_center = (cap_bbox.x0 + cap_bbox.x1) / 2
                    other_center = (other_bbox.x0 + other_bbox.x1) / 2
                    if abs(cap_center - other_center) < page_w * 0.3:
                        if other_bbox.y0 < cap_bbox.y0:
                            top_y = max(top_y, other_bbox.y1)
                        else:
                            bottom_y = min(bottom_y, other_bbox.y0)

            # 阴影墙阻挡 (保留原代码优秀的防重叠逻辑)
            for crop in completed_crops:
                crop_center = (crop.x0 + crop.x1) / 2
                cap_center = (cap_bbox.x0 + cap_bbox.x1) / 2
                if abs(crop_center - cap_center) < page_w * 0.3:
                    if crop.y0 < cap_bbox.y0:
                        top_y = max(top_y, crop.y1)
                    else:
                        bottom_y = min(bottom_y, crop.y0)

            # 筛选出落在安全区内的视觉元素
            if is_figure and figure_visuals:
                local_visuals = figure_visuals
            elif is_table and table_visuals:
                local_visuals = table_visuals
            else:
                local_visuals = []
                for r in visual_rects:
                    center_x = (r.x0 + r.x1) / 2
                    center_y = (r.y0 + r.y1) / 2
                    if left_x <= center_x <= right_x and top_y <= center_y <= bottom_y:
                        local_visuals.append(r)

            # ==========================================
            # 核心优化 2：强制包含图注名字！
            # ==========================================
            margin = 3 if (is_figure or is_table) else 15
            if local_visuals:
                # 算出图片的最小包围盒
                min_y = min([r.y0 for r in local_visuals])
                max_y = max([r.y1 for r in local_visuals])
                min_x = min([r.x0 for r in local_visuals])
                max_x = max([r.x1 for r in local_visuals])

                if is_figure:
                    min_y = include_top_text_block(
                        blocks, min_y, min_x, max_x, cap_bbox.y0
                    )
                
                # ！！！把图注本身的坐标强行合并进去，绝对不丢掉名字！！！
                min_y = min(min_y, cap_bbox.y0)
                max_y = max(max_y, cap_bbox.y1)
                min_x = min(min_x, cap_bbox.x0)
                max_x = max(max_x, cap_bbox.x1)

                crop_rect = fitz.Rect(max(0, min_x - margin), 
                                      max(0, min_y - margin), 
                                      min(page_w, max_x + margin), 
                                      min(page_h, max_y + margin))
            else:
                # 极端回退：只截取安全区内的一段，且强行包含图注
                if is_figure:
                    crop_rect = fitz.Rect(left_x, max(top_y, cap_bbox.y0 - page_h * 0.3), right_x, cap_bbox.y1 + margin)
                else:
                    crop_rect = fitz.Rect(left_x, max(0, cap_bbox.y0 - margin), right_x, min(bottom_y, cap_bbox.y1 + page_h * 0.3))

            completed_crops.append(crop_rect)

            # 截图保存
            pix = page.get_pixmap(clip=crop_rect, dpi=300, alpha=False)
            mode = "RGBA" if pix.alpha else "RGB"
            img = Image.frombytes(mode, [pix.width, pix.height], pix.samples)

            safe_name = sanitize_filename(asset_name)
            image_filename = os.path.join(OUTPUT_IMAGES_DIR, f"{safe_name}.{IMAGE_FORMAT}")
            
            save_format = 'JPEG' if IMAGE_FORMAT in ['jpg', 'jpeg'] else IMAGE_FORMAT.upper()
            img.save(image_filename, format=save_format, quality=IMAGE_QUALITY)
            asset_files_map[asset_name] = image_filename
            
            print(f"✅ 抓取成功: {asset_name} -> {image_filename}")

    document.close()
    print(f"\n🎉 运行完成！共抓取到 {len(asset_files_map)} 个图表资产。")

if __name__ == "__main__":
    main()
