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

    def test_logo_registry_records(self):
        from Products.GenericSetup.tests.common import DummyImportContext
        from plone.app.registry.exportimport.handler import RegistryImporter
        from bika.coa.reportview import MultiReportView, SingleReportView
        portal = self.layer["portal"]
        request = self.layer["request"]
        registry = portal.portal_registry
        path = resource_filename("bika.coa", "profiles/default/registry.xml")
        with open(path, "rb") as stream:
            context = DummyImportContext(portal, purge=False)
            RegistryImporter(registry, context).importDocument(stream.read())
        for name, height in (("senaite.coa_logo_styles", "68px"),
                             ("senaite.coa_logo_accredition_styles", "48px")):
            self.assertEqual(registry[name], {"height": height})
            self.assertIsNone(registry.records[name].field.interfaceName)

        views = (SingleReportView(portal, request), MultiReportView([], request))
        for logo, accreditation in (("68px", "48px"), ("83px", "39px")):
            if logo == "83px":
                registry["senaite.coa_logo_styles"] = {"height": logo}
                registry["senaite.coa_logo_accredition_styles"] = {
                    "height": accreditation}
            for view in views:
                styles = view.get_coa_styles()
                self.assertIn("height:%s;" % logo, styles["logo_styles"])
                self.assertIn("height:%s;" % accreditation, styles["ac_styles"])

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

    def test_toolbar_logo_priority(self):
        from bika.coa.reportview import MultiReportView, SingleReportView
        from plone.formwidget.namedfile.converter import b64encode_file
        from senaite.core.browser.globals.sitelogo import get_site_logo_version

        portal = self.layer["portal"]
        request = self.layer["request"]
        registry = portal.portal_registry
        key = "senaite.toolbar_logo"
        base = portal.absolute_url()
        default = base + "/++plone++bika.ui.static/assets/images/bikalimslogo.jpg"
        views = (MultiReportView([], request), SingleReportView(portal, request))
        portal.setup.setSiteLogo(None)
        for value in (u"/++plone++senaite.core.static/images/senaite.svg", u""):
            registry[key] = value
            for view in views:
                self.assertEqual(view.get_toolbar_logo(), default)
        registry[key] = u"/custom.jpg"
        for view in views:
            self.assertEqual(view.get_toolbar_logo(), base + "/custom.jpg")
        logo = b64encode_file("lab.jpg", "lab logo")
        portal.setup.setSiteLogo(logo)
        for view in views:
            self.assertEqual(view.get_toolbar_logo(),
                             base + "/@@site-logo/lab.jpg?v=" +
                             get_site_logo_version(logo))
