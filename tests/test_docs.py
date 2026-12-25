"""Backtest figures quoted in README must match reports/backtest.json (the single source)."""

import importlib.util
import json
import re
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import radar
import strategy

ROOT = Path(__file__).resolve().parent.parent


def fmt(v):
    return f'{"+" if v >= 0 else "−"}{abs(v) * 100:.1f}%'


class DocsTests(unittest.TestCase):
    def setUp(self):
        self.rule = json.loads((ROOT / 'reports/backtest.json').read_text())['rule']
        self.readme = (ROOT / 'README.md').read_text()

    def test_report_is_for_the_current_rule(self):
        self.assertEqual(self.rule['rule'], strategy.RULE_VERSION)
        self.assertEqual(self.rule['cost'], strategy.COST)

    def test_readme_quotes_the_report(self):
        for key, value in (('strategy', 'cagr'), ('strategy', 'mdd'), ('benchmark', 'cagr'), ('equal_weight', 'cagr')):
            text = fmt(self.rule[key][value])
            self.assertIn(text, self.readme, f'README 中的 {key}.{value} 应为 {text}（来自 reports/backtest.json）')

    def test_page_summary_reads_the_report(self):
        s = radar.backtest_summary()
        self.assertAlmostEqual(s['cagr'], self.rule['strategy']['cagr'])
        self.assertEqual(s['start'], self.rule['start'])


class PageTests(unittest.TestCase):
    def test_published_page_is_complete_and_self_contained(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ('dashboard.html', 'radar.css', 'radar.js'):
                shutil.copy(ROOT / name, root / name)
            shutil.copytree(ROOT / 'fonts', root / 'fonts')
            with patch.object(radar, 'ROOT', root):
                radar.publish({'rows': [], 'note': '</script>'})
            page = (root / 'index.html').read_text()
        self.assertEqual(re.findall(r'__[A-Z]+__', page), [])
        self.assertIn('data:font/woff2;base64,', page)
        self.assertNotIn('"</script>', page)
        # Fonts, styles and scripts are embedded: nothing is fetched when the page opens.
        self.assertEqual(re.findall(r'(?:src=|url\()["\']?(?:https?:|\./|/)', page), [])

    def test_heading_font_covers_every_heading_character(self):
        spec = importlib.util.spec_from_file_location('font_build', ROOT / 'fonts/build.py')
        build = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(build)
        chars = build.heading_characters()
        self.assertGreater(len(chars), 150)
        missing = chars - build.covered_characters((ROOT / 'fonts/fonts.css').read_text(), 'Heading SC')
        self.assertEqual(sorted(missing), [], '标题字体缺字：运行 python fonts/build.py')

    def test_ruler_uses_the_rule_turnover_floor(self):
        floor = re.search(r'const MIN_TURNOVER = (\S+);', (ROOT / 'radar.js').read_text())
        self.assertEqual(float(floor.group(1)), strategy.MIN_ADTV)


if __name__ == '__main__':
    unittest.main()
