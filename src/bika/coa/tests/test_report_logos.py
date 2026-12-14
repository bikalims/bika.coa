# -*- coding: utf-8 -*-
"""Exercise the accreditation section without client-specific sample data."""

import unittest
from glob import glob

from pkg_resources import resource_filename
from Products.PageTemplates.PageTemplate import PageTemplate
from senaite.core.tests.layers import BASE_TESTING


class LogoView(object):
    __allow_access_to_unprotected_subobjects__ = {"get_resource_url": True,
                                                 "get_accreditation_logo_url": True}

    def get_accreditation_logo_url(self):
        return self.logo

    def get_resource_url(self, name, prefix):
        return "/fallback/" + name


class TestReportLogos(unittest.TestCase):
    layer = BASE_TESTING

    def test_accreditation_blocks(self):
        folder = resource_filename("bika.coa", "reports")
        checked = []
        for path in sorted(glob(folder + "/*.pt")):
            with open(path, "rb") as stream:
                source = stream.read().decode("utf-8")
            full_template = PageTemplate()
            full_template.write(source)
            self.assertFalse(full_template._v_errors, path)
            self.assertNotIn("accreditation_logo/absolute_url", source, path)
            if "accreditation_logo" not in source:
                continue
            start = source.index("accreditation_logo view/")
            start = source.rindex("<div", 0, start)
            end = source.index("</div>", start) + len("</div>")
            template = PageTemplate()
            template.write(source[start:end])
            self.assertFalse(template._v_errors, path)
            view = LogoView()
            lab = {"LaboratoryAccredited": True, "AccreditationReference": "A"}
            context = dict(view=view, laboratory=lab, styles={"ac_styles": ""})
            url = "/lab/@@images/accreditation_body_logo"
            for logo in (url, None):
                view.logo = logo
                html = template.pt_render(extra_context=context)
                expected = view.logo or "/fallback/AccreditationBodyLogo.png"
                self.assertIn('src="%s"' % expected, html, path)
                self.assertEqual(html.count("<img"), 1, path)
            lab["LaboratoryAccredited"] = False
            self.assertNotIn("<img", template.pt_render(extra_context=context),
                             path)
            checked.append(path)
        self.assertTrue(checked)
