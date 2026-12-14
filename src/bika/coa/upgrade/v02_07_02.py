# -*- coding: utf-8 -*-
"""Recover CSVs after core has converted ARReport to ResultsReport."""
from Acquisition import aq_base
from Products.Archetypes.annotations import AT_ANN_STORAGE
from plone.app.blob.field import BlobWrapper
from senaite.core.catalog import REPORT_CATALOG
from senaite.core.migration.migrator import ATTRIBUTE_STORAGE
from zope.annotation.interfaces import IAnnotations

from bika.coa import logger
from bika.coa.extenders.arreport import IExtendedResultsReport
from bika.coa.setuphandlers import add_results_report_extras_behavior
from bika.lims import api


def restore_csv(report):
    """Read only retained AT data. Never re-store or publish a report."""
    behavior = IExtendedResultsReport(report)
    if behavior.csv is not None:
        return False
    raw = IAnnotations(report).get(ATTRIBUTE_STORAGE, {})
    annotations = raw.get("__annotations__", {})
    value = annotations.get(AT_ANN_STORAGE + "-CSV")
    if value is None:
        value = raw.get("CSV")
    if value is None:
        return False
    value = aq_base(value)
    if isinstance(value, BlobWrapper):
        value = {"data": value.data,
                 "filename": value.getFilename() or u"report.csv",
                 "contentType": value.getContentType() or "text/csv"}
    behavior.csv = value
    return True


def upgrade(tool):
    portal = tool.aq_inner.aq_parent
    catalog = api.get_tool(REPORT_CATALOG, context=portal)
    if catalog(portal_type="ARReport"):
        raise RuntimeError("Finish the core ARReport migration before COA 2.7.2")
    add_results_report_extras_behavior(portal)
    restored = 0
    for brain in catalog(portal_type="ResultsReport"):
        if restore_csv(brain.getObject()):
            restored += 1
    logger.info("Restored CSV files on %d Results Reports", restored)
