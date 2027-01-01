import ast
import glob
import os
from unittest.mock import MagicMock

from bs4 import BeautifulSoup

from package.utils.image_source_cache import extract_clean_image_candidates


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


def test_extract_clean_image_candidates_uses_parser_contract():
    soup = BeautifulSoup("<html><body><img src='https://example.com/a.jpg'></body></html>", "html.parser")
    parser = MagicMock()
    parser.parse_image_urls.return_value = [
        {"url": "https://example.com/from-parser.jpg", "label": "外観", "category": "exterior"},
        {"url": "https://example.com/from-parser.jpg", "label": "dup", "category": "exterior"},
    ]

    result = extract_clean_image_candidates(soup, "https://example.com/detail/1", parser=parser)
    parser.parse_image_urls.assert_called_once_with(soup, "https://example.com/detail/1")
    assert len(result) == 1
    assert result[0]["url"] == "https://example.com/from-parser.jpg"
