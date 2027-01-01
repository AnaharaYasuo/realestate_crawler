import ast
import glob
import os
import re
from unittest.mock import MagicMock

from bs4 import BeautifulSoup

from package.utils.image_handler import _pick_img_src, clean_images, extract_images_from_soup
from package.utils.image_source_cache import extract_clean_image_candidates


def _load_parser_base_methods():
    base_path = os.path.join(
        os.path.dirname(__file__), "..", "..", "package", "parser", "baseParser.py"
    )
    with open(base_path, "r", encoding="utf-8") as f:
        src = f.read()
    tree = ast.parse(src)
    methods = {}
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "ParserBase":
            for item in node.body:
                if isinstance(item, ast.FunctionDef) and item.name in (
                    "_extract_scoped_image_urls",
                    "parse_image_urls",
                ):
                    code = ast.get_source_segment(src, item)
                    dedented = "\n".join(
                        ln[4:] if ln.startswith("    ") else ln for ln in code.splitlines()
                    )
                    ns = {"BeautifulSoup": BeautifulSoup, "re": re}
                    exec(dedented, ns)
                    methods[item.name] = ns[item.name]
    return methods


def test_all_36_site_parsers_implement_or_inherit_parse_image_urls():
    base_dir = os.path.join(
        os.path.dirname(__file__), "..", "..", "package", "parser"
    )
    parser_files = [
        p for p in sorted(glob.glob(os.path.join(base_dir, "*Parser.py")))
        if os.path.basename(p) != "baseParser.py"
    ]
    assert len(parser_files) == 36

    all_classes = {}
    for path in parser_files:
        fname = os.path.basename(path)
        with open(path, "r", encoding="utf-8") as f:
            tree = ast.parse(f.read(), filename=fname)
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                bases = [ast.unparse(b) for b in node.bases]
                has_method = any(
                    isinstance(b, ast.FunctionDef) and b.name == "_parseImageUrls"
                    for b in node.body
                )
                all_classes[node.name] = (fname, bases, has_method)

    def inherits_method(cls_name, seen=None):
        if seen is None:
            seen = set()
        if cls_name in seen or cls_name not in all_classes:
            return False
        seen.add(cls_name)
        _, bases, has_method = all_classes[cls_name]
        if has_method:
            return True
        return any(inherits_method(b, seen) for b in bases)

    missing = [name for name in all_classes if not inherits_method(name)]
    assert missing == [], f"Classes missing _parseImageUrls: {missing}"


def test_extract_scoped_image_urls_does_not_leak_outside_containers():
    methods = _load_parser_base_methods()

    class StubParser:
        BASE_URL = "https://example.com"
        _extract_scoped_image_urls = methods["_extract_scoped_image_urls"]

    soup = BeautifulSoup(
        """
        <div class="gallery"><img src="/photos/target_1.jpg" alt="外観"></div>
        <div class="recommend"><img src="/photos/other_prop.jpg" alt="別物件"></div>
        <img src="/assets/banner.jpg" alt="バナー">
        """,
        "html.parser",
    )
    items = StubParser()._extract_scoped_image_urls(
        soup,
        "https://example.com/detail/1",
        container_selectors=(".gallery",),
    )
    assert [i["url"] for i in items] == ["https://example.com/photos/target_1.jpg"]

    # When selector matches nothing, MUST return [] rather than scanning entire page
    empty = StubParser()._extract_scoped_image_urls(
        soup,
        "https://example.com/detail/1",
        container_selectors=(".nonexistent",),
    )
    assert empty == []


def test_pick_img_src_prefers_lazy_attributes_over_placeholder():
    soup = BeautifulSoup(
        '<img src="/images/loading_115.gif" data-original="/images/real_photo.jpg">',
        "html.parser",
    )
    img = soup.find("img")
    assert _pick_img_src(img) == "/images/real_photo.jpg"
    cleaned = clean_images(extract_images_from_soup(soup, "https://example.com/"))
    assert [c["url"] for c in cleaned] == ["https://example.com/images/real_photo.jpg"]


def test_misawa_regex_extracts_embedded_urls():
    misawa_path = os.path.join(
        os.path.dirname(__file__), "..", "..", "package", "parser", "misawaParser.py"
    )
    with open(misawa_path, "r", encoding="utf-8") as f:
        src = f.read()
    tree = ast.parse(src)
    target = next(
        n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "MisawaParser"
    )
    fn_node = next(
        b for b in target.body if isinstance(b, ast.FunctionDef) and b.name == "_parseImageUrls"
    )
    code = ast.get_source_segment(src, fn_node)
    dedented = "\n".join(ln[4:] if ln.startswith("    ") else ln for ln in code.splitlines())
    ns = {"BeautifulSoup": BeautifulSoup, "re": re}
    exec(dedented, ns)

    html = """
    <script>
      var photos = ["https://rims.misawa.co.jp/images/original/REMST09537514-0.jpg",
                    "https://rims.misawa.co.jp/images/original/REMST09537514-1.jpeg"];
    </script>
    """
    soup = BeautifulSoup(html, "html.parser")
    items = ns["_parseImageUrls"](object(), soup, "https://realestate.misawa.co.jp/search/sale/detail/9537514/")
    assert [i["url"] for i in items] == [
        "https://rims.misawa.co.jp/images/original/REMST09537514-0.jpg",
        "https://rims.misawa.co.jp/images/original/REMST09537514-1.jpeg",
    ]


def test_extract_clean_image_candidates_uses_parser_contract():
    soup = BeautifulSoup(
        "<html><body><img src='https://example.com/a.jpg'></body></html>", "html.parser"
    )
    parser = MagicMock()
    parser.parse_image_urls.return_value = [
        {"url": "https://example.com/from-parser.jpg", "label": "外観", "category": "exterior"},
        {"url": "https://example.com/from-parser.jpg", "label": "dup", "category": "exterior"},
    ]

    result = extract_clean_image_candidates(soup, "https://example.com/detail/1", parser=parser)
    parser.parse_image_urls.assert_called_once_with(soup, "https://example.com/detail/1")
    assert len(result) == 1
    assert result[0]["url"] == "https://example.com/from-parser.jpg"


def test_kenbiya_extracts_only_box_photo_gallery_upload_images():
    methods = _load_parser_base_methods()

    class StubKenbiyaParser:
        BASE_URL = "https://www.kenbiya.com"
        _extract_scoped_image_urls = methods["_extract_scoped_image_urls"]
        parse_image_urls = methods["parse_image_urls"]

        def _parseImageUrls(self, response: BeautifulSoup, page_url: str = "") -> list[dict[str, str]]:
            return self._extract_scoped_image_urls(
                response,
                page_url,
                container_selectors=("#box_photo_gallery",),
                url_include_substrings=("/upload/p",),
            )

    kenbiya_html = """
    <html><body>
      <img src="/images/banner/bnr_top_fw_baikyaku_satei_a.jpg" alt="banner">
      <div id="box_photo_gallery">
        <div class="inner">
          <div class="box_photo_large"><div id="p_large">
            <img src="/upload/p4933/4933513/1789547357457-s4o.jpg" alt="外観_画像1">
          </div></div>
          <div id="box_photo_thumb"><ul>
            <li class="current"><img src="/upload/p4933/4933513/1789547357457-s4o.jpg" alt="外観_画像1"></li>
          </ul></div>
        </div>
      </div>
      <div class="news">
        <img src="/upload/column_list_image/20240925103256285_t2exj25c.png" alt="column">
        <img src="/news_img/thumbs/10845/124384-thumb-20261223000007.png" alt="news">
      </div>
    </body></html>
    """
    soup = BeautifulSoup(kenbiya_html, "html.parser")
    items = StubKenbiyaParser().parse_image_urls(
        soup,
        "https://www.kenbiya.com/pp3/s/tokyo/setagaya-ku/re_4933513luu/",
    )
    assert [i["url"] for i in items] == [
        "https://www.kenbiya.com/upload/p4933/4933513/1789547357457-s4o.jpg"
    ]

