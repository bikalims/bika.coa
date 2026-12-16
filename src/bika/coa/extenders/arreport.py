from AccessControl import ClassSecurityInfo
from Products.CMFCore import permissions
from Acquisition import aq_base
from plone.autoform.interfaces import IFormFieldProvider
from plone.namedfile.field import NamedBlobFile as NamedBlobFileField
from plone.namedfile.file import NamedBlobFile
from plone.supermodel import model
from zope.interface import Interface
from zope.interface import implementer
from zope.component import adapter
from zope.interface import provider


from bika.lims import api
from bika.coa import _


class IExtendedResultsReportMarker(Interface):
    pass


@provider(IFormFieldProvider)
class IExtendedResultsReport(model.Schema):
    """
    Extended Page content type schema with an extra field
    """
    model.fieldset(
        "default",
        label=_(u"Results Report"),
        fields=[
            "csv",
        ]
    )

    csv = NamedBlobFileField(
        title=_(u"CSV"),
        description=_(u"CSV file of the report"),
        required=False,
        default=None,
    )


@implementer(IExtendedResultsReport)
@adapter(IExtendedResultsReportMarker)
class ExtendedResultsReport(object):
    security = ClassSecurityInfo()

    def __init__(self, context):
        self.context = context

    @security.protected(permissions.View)
    def getCSV(self):
        return getattr(aq_base(self.context), "csv", None)

    getRawCSV = getCSV

    @security.protected(permissions.ModifyPortalContent)
    def setCSV(self, value):
        """Use the behaviour field and retain the existing storage location."""
        if isinstance(value, bytes):
            value = {"data": value}
        if isinstance(value, dict):
            value = NamedBlobFile(
                data=value["data"],
                filename=api.safe_unicode(value.get("filename") or "report.csv"),
                contentType=value.get("contentType") or "text/csv")
        field = IExtendedResultsReport["csv"]
        field.validate(value)
        field.set(self.context, value)

    csv = property(getCSV, setCSV)
    CSV = csv


def get_report_csv(report):
    behavior = IExtendedResultsReport(report, None)
    return behavior.csv if behavior is not None else None
