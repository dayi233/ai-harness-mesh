"""Static coverage for built-in labels, with no client, account or network access."""
import json
import re
import unittest

from bridge_gui import HTML_PAGE
from mesh_i18n import ENGLISH, UI_SCRIPT


class LocaleTests(unittest.TestCase):
    def test_every_literal_is_in_the_catalog(self):
        keys = set(re.findall(r'uiLabel\("([^"]+)"\)', HTML_PAGE))
        keys.update(re.findall(r'data-ui-(?:label|title)="([^"]+)"', HTML_PAGE))
        self.assertGreater(len(keys), 400)
        self.assertEqual(keys - ENGLISH.keys(), set())
        self.assertEqual([k for k, v in ENGLISH.items() if not v.strip() or re.search("[一-鿿]", v)], [])

    def test_inline_catalog_is_safe_and_self_contained(self):
        self.assertNotIn("</script", UI_SCRIPT.lower())
        self.assertEqual(HTML_PAGE.count("const UI_EN = "), 1)
        encoded = UI_SCRIPT.split(" = ", 1)[1]
        self.assertEqual(json.JSONDecoder().raw_decode(encoded)[0], ENGLISH)
        self.assertLess(HTML_PAGE.index("const UI_EN"), HTML_PAGE.index("applyLanguage();"))

    def test_language_choices_are_accessible_in_both_places(self):
        for code in ('"zh-CN"', '"en"'):
            self.assertIn(code, UI_SCRIPT)
        for marker in ("languageOptions(true)", "languageOptions(false)", 'case "set-language":'):
            self.assertIn(marker, HTML_PAGE)
        self.assertIn("aria-pressed", UI_SCRIPT)
        self.assertIn("document.documentElement.lang", UI_SCRIPT)
        self.assertIn("harness_ui_language_v1", UI_SCRIPT)

    def test_connection_status_and_authorization_are_translated(self):
        for key in ("自动同步 · ", "重试主责", "推理强度", "投递失败", "等待监听心跳",
                    "连接共享会话", "候选写入范围需要在章程中手动确认",
                    "等待宿主上报模型目录，请确认插件已升级并重启客户端"):
            self.assertIn(key, ENGLISH)
        self.assertIn("approval", ENGLISH[" · RW 需手动签发"])
        self.assertIn("read-only", ENGLISH["候选允许写入路径（可选，每行一个；留空则全员默认章程只读）"])
