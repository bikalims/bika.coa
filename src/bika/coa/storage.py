# -*- coding: utf-8 -*-

from plone.namedfile.file import NamedBlobFile

from bika.lims import api
from bika.coa.extenders.arreport import IExtendedResultsReport
from bika.coa.idserver import get_coa_number
from senaite.impress import logger
from senaite.impress.decorators import synchronized
from senaite.impress.storage import PdfReportStorageAdapter as PRSA


class PdfReportStorageAdapter(PRSA):
    """Storage adapter for PDF reports
    """

    def store(self, pdf, html, uids, metadata=None, csv_text=None, coa_num=""):
        """Store once per PDF and publish in the caller's transaction."""
        samples = [api.get_object_by_uid(uid) for uid in uids]
        if not samples or any(sample is None for sample in samples):
            raise ValueError("A report requires valid samples")
        primary = max(samples, key=lambda sample: sample.ClientSampleID or "")
        report = self.create_report(
            primary, pdf, html, uids, dict(metadata or {}),
            csv_text=csv_text, coa_num=coa_num)
        self.notify_stored([report])
        return [report]

    @synchronized(max_connections=1)
    def create_report(self, parent, pdf, html, uids, metadata,
                      csv_text=None, coa_num=""):
        """Create the report without resetting earlier work in this request."""
        parent_id = api.get_id(parent)
        logger.info("Create Report for {} ...".format(parent_id))

        if not coa_num:
            coa_num = self.get_coa_number()

        # Convert PDF binary data to NamedBlobFile
        pdf_filename = "{}.pdf".format(coa_num)
        pdf_blob = NamedBlobFile(
            data=pdf,
            filename=api.safe_unicode(pdf_filename),
            contentType="application/pdf"
        )
        report = api.create(
            parent,
            "ResultsReport",
            sample=api.get_uid(parent),
            contained_samples=uids if uids else [],
            pdf=pdf_blob,
            metadata=metadata if metadata else {})

        if csv_text is not None:
            IExtendedResultsReport(report).csv = NamedBlobFile(
                data=csv_text,
                filename=api.safe_unicode("{}.csv".format(coa_num)),
                contentType="text/csv")

        logger.info("Create Report for {} [DONE]".format(parent_id))

        return report

    def get_coa_number(self):
        return get_coa_number(self.context)
