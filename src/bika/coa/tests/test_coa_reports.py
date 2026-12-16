# -*- coding: utf-8 -*-
import unittest

from bs4 import BeautifulSoup

import bika.coa.extenders
from bika.coa.ajax import AjaxPublishView
from bika.coa.extenders.arreport import IExtendedResultsReport
from bika.coa.setuphandlers import add_results_report_extras_behavior
from bika.coa.storage import PdfReportStorageAdapter
from bika.coa.upgrade.v02_07_02 import upgrade
from bika.lims import api
from bika.lims.utils.analysisrequest import create_analysisrequest
from bika.lims.workflow import doActionFor
from DateTime import DateTime
from plone.app.testing import FunctionalTesting
from plone.app.testing import PloneSandboxLayer
from plone.app.testing import setRoles
from plone.app.testing import TEST_USER_ID
from plone.dexterity.schema import SCHEMA_CACHE
from senaite.core.migration.migrator import ContentMigrator
from senaite.core.tests.layers import BASE_LAYER_FIXTURE


class ReportLayer(PloneSandboxLayer):
    defaultBases = (BASE_LAYER_FIXTURE,)

    def setUpZope(self, app, configurationContext):
        self.loadZCML(package=bika.coa.extenders, name="arreport.zcml")

    def setUpPloneSite(self, portal):
        add_results_report_extras_behavior(portal)


class TestReports(unittest.TestCase):
    layer = FunctionalTesting(bases=(ReportLayer(),), name="COA:Reports")

    def setUp(self):
        portal = self.portal = self.layer["portal"]
        setRoles(portal, TEST_USER_ID, ["LabManager", "Manager"])
        portal.setup.setSelfVerificationEnabled(True)
        self.client = api.create(portal.clients, "Client", Name="Fish",
                                 ClientID="FISH")
        self.contact = api.create(self.client, "Contact", Firstname="Ana",
                                  Lastname="Lake")
        self.kind = api.create(portal.setup.sampletypes, "SampleType",
                               title="Water", Prefix="W")
        category = api.create(portal.setup.analysiscategories,
                              "AnalysisCategory", title="Chemistry")
        self.service = api.create(portal.bika_setup.bika_analysisservices,
                                  "AnalysisService", title="pH",
                                  Category=category, Keyword="PH")
        self.request = api.get_request()
        self.storage = PdfReportStorageAdapter(self.client, self.request)

    def sample(self, name, verify=True):
        values = dict(Client=self.client.UID(), Contact=self.contact.UID(),
                      DateSampled=DateTime().strftime("%Y-%m-%d"),
                      ClientSampleID=name, SampleType=self.kind.UID())
        sample = create_analysisrequest(self.client, self.request, values,
                                        [self.service.UID()])
        doActionFor(sample, "receive")
        for analysis in sample.getAnalyses(full_objects=True):
            analysis.setResult(5)
            doActionFor(analysis, "submit")
            if verify:
                doActionFor(analysis, "verify")
        return sample

    def store(self, samples, csv=b"pH,5"):
        reports = self.storage.store(
            b"%PDF-test", "", [s.UID() for s in samples],
            csv_text=csv, coa_num="COA-1")
        self.assertEqual(1, len(reports))
        return reports[0]

    def actions(self, sample):
        return [entry.get("action") for entry in api.get_review_history(sample)]

    def test_dx_report_settings(self):
        from bika.coa.reportview import MultiReportView, SingleReportView
        for view in (SingleReportView(self.client, self.request),
                     MultiReportView([], self.request)):
            self.assertEqual(view.setup.instance, self.portal.setup)
            self.assertEqual(view.laboratory.instance,
                             self.portal.setup.laboratory)
            styles = view.get_coa_styles()
            self.assertEqual(styles["logo_styles"], "height:15px;")
            self.assertIn("max-height:68px;", styles["ac_styles"])

    def test_publish_and_republish(self):
        first = self.sample("A")
        last = self.sample("Z")
        report = self.store([first, last])
        self.assertEqual(last.UID(), report.getSample().UID())
        self.assertEqual(u"COA-1.pdf", report.pdf.filename)
        csv = IExtendedResultsReport(report).csv
        self.assertEqual(u"COA-1.csv", csv.filename)
        self.assertEqual(b"pH,5", csv.data)
        for sample in (first, last):
            self.assertEqual("published", api.get_review_status(sample))
            self.assertEqual(1, self.actions(sample).count("publish"))
        self.store([first])
        self.assertIn("republish", self.actions(first))
        self.assertNotIn("republish", self.actions(last))

    def test_prepublish(self):
        sample = self.sample("B", verify=False)
        self.store([sample])
        self.assertIn("prepublish", self.actions(sample))
        self.assertEqual("to_be_verified", api.get_review_status(sample))

    def test_rollback_second_pdf(self):
        sample = self.sample("C")
        before = set(sample.objectIds())
        view = AjaxPublishView(self.client, self.request)
        html = BeautifulSoup("<div></div>", "html.parser")
        self.assertRaisesRegexp(ValueError, "Invalid report sample UID",
                                view.store_reports, self.storage, self,
                          [b"pdf", b"pdf"], [html, html], ["a", "b"],
                          [[sample.UID()], ["invalid"]], {}, "COA-2", "save")
        self.assertEqual("verified", api.get_review_status(sample))
        self.assertEqual(before, set(sample.objectIds()))

    def to_html(self, html):
        return str(html)

    def test_migrate_csv(self):
        from Products.Archetypes.annotations import AT_ANN_STORAGE
        from plone.app.blob.field import BlobWrapper
        from plone.namedfile.file import NamedBlobFile
        from ZODB.blob import Blob

        sample = self.sample("D")
        report = self.store([sample], csv=None)
        actions = self.actions(sample)
        uid = report.UID()
        wrapper = BlobWrapper("text/csv")
        blob = Blob()
        with blob.open("w") as stream:
            stream.write(b"legacy,5")
        wrapper.setBlob(blob)
        wrapper.setFilename("old.csv")

        class Legacy(object):
            pass

        src = Legacy()
        src.__annotations__ = {AT_ANN_STORAGE + "-CSV": wrapper}
        ContentMigrator(src, report).copy_attributes(src, report)

        # The former core results-report upgrade wrote directly to target.csv.
        migrated = self.store([self.sample("F")], csv=None)
        ContentMigrator(src, migrated).copy_attributes(src, migrated)
        migrated.csv = NamedBlobFile(
            data=b"core,7", filename=u"core.csv", contentType="text/csv")

        # Core has migrated the report before COA enables its CSV behavior.
        fti = self.portal.portal_types["ResultsReport"]
        original = fti.behaviors
        self.addCleanup(SCHEMA_CACHE.invalidate, fti)
        self.addCleanup(setattr, fti, "behaviors", original)
        behavior_name = IExtendedResultsReport.__identifier__
        fti.behaviors = tuple(name for name in original
                              if name != behavior_name)
        SCHEMA_CACHE.invalidate(fti)
        self.assertIsNone(IExtendedResultsReport(report, None))
        self.assertIsNone(IExtendedResultsReport(migrated, None))

        upgrade(self.portal.portal_setup)
        behavior = IExtendedResultsReport(report)
        self.assertEqual(b"legacy,5", behavior.csv.data)
        self.assertEqual(u"old.csv", behavior.csv.filename)
        behavior.csv = b"newer"
        upgrade(self.portal.portal_setup)
        self.assertEqual(b"newer", behavior.csv.data)
        existing = IExtendedResultsReport(migrated).csv
        self.assertEqual(b"core,7", existing.data)
        self.assertEqual(u"core.csv", existing.filename)
        self.assertEqual("text/csv", existing.contentType)
        self.assertEqual(uid, report.UID())
        self.assertEqual(b"%PDF-test", report.pdf.data)
        self.assertEqual(sample.UID(), report.getSample().UID())
        self.assertEqual(actions, self.actions(sample))

    def test_multiple_pdfs(self):
        from bika.coa.browser.publish.emailview import EmailView

        samples = [self.sample("A"), self.sample("B")]
        groups = [[s.UID()] for s in samples]
        htmls = [BeautifulSoup('<span name="coa_num">%s</span>' % num,
                               "html.parser") for num in ("A", "B")]
        view = AjaxPublishView(self.client, self.request)
        url = view.store_reports(
            self.storage, self, [b"pdf1", b"pdf2"], htmls, [b"a", b"b"],
            groups, {"template": "Multi.pt"}, "B", "email")
        reports = [api.get_object_by_uid(uid)
                   for uid in url.split("?uids=")[1].split(",")]
        self.assertEqual(2, len(reports))
        for index, report in enumerate(reports):
            self.assertEqual(groups[index], report.metadata["contained_requests"])
            self.assertEqual(["A.pdf", "B.pdf"][index], report.pdf.filename)
            csv = IExtendedResultsReport(report).csv
            self.assertEqual(["A.csv", "B.csv"][index], csv.filename)
            self.assertEqual([b"a", b"b"][index], csv.data)
            self.assertEqual("published", api.get_review_status(samples[index]))

        class Preview(EmailView):
            enabled = False

            def email_csv_report_enabled(self):
                return self.enabled

            @property
            def reports(self):
                return reports

            @property
            def attachments(self):
                return []

        preview = Preview(self.client, self.request)
        self.assertEqual(2, len(preview.generated_attachments))
        self.assertEqual(2, len(preview.email_attachments))
        preview.enabled = True
        self.assertEqual(3, len(preview.generated_attachments))
        self.assertEqual(3, len(preview.email_attachments))

    def test_upgrade_without_csv(self):
        report = self.store([self.sample("E")], csv=None)
        upgrade(self.portal.portal_setup)
        self.assertIsNone(IExtendedResultsReport(report).csv)

    def test_lims_geochemistry_and_timeseries(self):
        from bika.coa.reportview import MultiReportView

        class Sample(object):
            Client = type("Client", (), {"title": "Client", "PostalAddress": {}})
            Batch = DateReceived = DatePublished = Profiles = None
            SampleTypeTitle = "Water"

            def getBatchID(self):
                return ""

            def getDateVerified(self):
                return None

            def get_formatted_result(self, analysis):
                return '[["0", "4"], ["1", "7"]]'

        sample = Sample()
        publisher = object.__new__(AjaxPublishView)
        rows = publisher.get_geochemistry_headers([sample], "COA-1")
        lab = self.portal.setup.laboratory
        self.assertIn(["Lab Name and Location", lab.getName(),
                       lab.getPhysicalAddress().get("city")], rows)

        class Analysis(object):
            ResultsRange = {"min": "0", "max": "6"}

        view = MultiReportView([], self.request)
        data = view.json_loads(view.get_timeseries_result(sample, Analysis()))
        self.assertEqual(data[0][1], {"val": "4", "OOR": False})
        self.assertEqual(data[1][1], {"val": "7", "OOR": True})
