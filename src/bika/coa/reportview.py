import json
from collections import OrderedDict
from operator import attrgetter
from DateTime import DateTime
from Products.Archetypes.public import DisplayList
from plone import api as ploneapi
from plone.formwidget.namedfile.converter import b64decode_file
from plone.registry.interfaces import IRegistry
from zope.component import getUtility
from zope.component._api import getAdapters

from bika.coa import _
from bika.coa import logger
from bika.coa.extenders.methodsupplier import get_method_supplier
from bika.coa.vocabulary import SEXES

from bika.lims import api
from bika.lims.api import _marker
from bika.lims.config import MAX_OPERATORS
from bika.lims.config import MIN_OPERATORS
from bika.lims.utils import formatDecimalMark
from bika.lims.utils.analysis import _format_decimal_or_sci
from bika.lims.interfaces import (
    IAnalysis,
    IReferenceAnalysis,
    IResultOutOfRange,
)
from bika.lims.catalog import SETUP_CATALOG
from bika.lims.content.analysisspec import ResultsRangeDict
from bika.coa.idserver import get_coa_number
from bika.lims.interfaces import IDuplicateAnalysis
from bika.lims.utils.analysis import format_uncertainty
from bika.lims.workflow import getTransitionUsers

from senaite.app.supermodel import SuperModel
from senaite.core.api import geo
from senaite.core.browser.globals.sitelogo import get_site_logo
from senaite.core.browser.globals.sitelogo import get_site_logo_version
from senaite.core.browser.viewlets.toolbar import LOGO as SENAITE_LOGO
from senaite.impress.decorators import returns_super_model
from senaite.impress.analysisrequest.model import SuperModel as SM
from senaite.impress.analysisrequest.reportview import MultiReportView as MRV
from senaite.impress.analysisrequest.reportview import SingleReportView as SRV

try:
    from senaite.timeseries.utils import format_timeseries
    from senaite.timeseries.browser.results import get_timeseries_analyses
except Exception:
    pass


LOGO = "/++plone++bika.ui.static/assets/images/bikalimslogo.jpg"
qc_list = []


def is_out_of_range(
    brain_or_object, result=_marker, spec_type="Specification"
):
    """
    Taken from bika.lims.api.analysis is_out_of_range and inculded the
    spec_type.
    :param spec_type: Specification type to be returned, it could the
    Specficification or PublicationSpecification type result_range
    """
    analysis = api.get_object(brain_or_object)
    if not IAnalysis.providedBy(
        analysis
    ) and not IReferenceAnalysis.providedBy(analysis):
        api.fail(
            "{} is not supported. Needs to be IAnalysis or "
            "IReferenceAnalysis".format(repr(analysis))
        )

    if result is _marker:
        result = api.safe_getattr(analysis, "getResult", None)

    if result in [None, ""]:
        # Empty result
        return False, False

    if IDuplicateAnalysis.providedBy(analysis):
        # Result range for duplicate analyses is calculated from the original
        # result, applying a variation % in shoulders. If the analysis has
        # result options enabled or string results enabled, system returns an
        # empty result range for the duplicate: result must match %100 with the
        # original result
        original = analysis.getAnalysis()
        original_result = original.getResult()

        # Does original analysis have a valid result?
        if original_result in [None, ""]:
            return False, False

        # Does original result type matches with duplicate result type?
        if api.is_floatable(result) != api.is_floatable(original_result):
            return True, True

        # Does analysis has result options enabled or non-floatable?
        if analysis.getResultOptions() or not api.is_floatable(
            original_result
        ):
            # Let's always assume the result is 'out from shoulders', cause we
            # consider the shoulders are precisely the duplicate variation %
            out_of_range = original_result != result
            return out_of_range, out_of_range

    elif not api.is_floatable(result):
        # A non-duplicate with non-floatable result. There is no chance to know
        # if the result is out-of-range
        return False, False

    # Convert result to a float
    result = api.to_float(result)

    # Note that routine analyses, duplicates and reference analyses all them
    # implement the function getResultRange:
    # - For routine analyses, the function returns the valid range based on the
    #   specs assigned during the creation process.
    # - For duplicates, the valid range is the result of the analysis the
    #   the duplicate was generated from +/- the duplicate variation.
    # - For reference analyses, getResultRange returns the valid range as
    #   indicated in the Reference Sample from which the analysis was created.
    result_range = None
    if spec_type == "Specification":
        result_range = api.safe_getattr(analysis, "getResultsRange", None)
    if spec_type == "PublicationSpecification":
        sample = analysis.getRequest()
        pub_spec = sample.getPublicationSpecification()
        result_ranges = api.safe_getattr(pub_spec, "getResultsRange", None)
        keyword = analysis.getKeyword()
        for index, i in enumerate(result_ranges):
            if i["keyword"] == keyword:
                result_range = i
                break

    if not result_range:
        # No result range defined or the passed in object does not suit
        return False, False

    # Maybe there is a custom adapter
    adapters = getAdapters((analysis,), IResultOutOfRange)
    for name, adapter in adapters:
        ret = adapter(result=result, specification=result_range)
        if not ret or not ret.get("out_of_range", False):
            continue
        if not ret.get("acceptable", True):
            # Out of range + out of shoulders
            return True, True
        # Out of range, but in shoulders
        return True, False

    result_range = ResultsRangeDict(result_range)

    # The assignment of result as default fallback for min and max guarantees
    # the result will be in range also if no min/max values are defined
    specs_min = api.to_float(result_range.min, result)
    specs_max = api.to_float(result_range.max, result)

    in_range = False
    min_operator = result_range.min_operator
    if min_operator == "geq":
        in_range = result >= specs_min
    else:
        in_range = result > specs_min

    max_operator = result_range.max_operator
    if in_range:
        if max_operator == "leq":
            in_range = result <= specs_max
        else:
            in_range = result < specs_max

    # If in range, no need to check shoulders
    if in_range:
        return False, False

    # Out of range, check shoulders. If no explicit warn_min or warn_max have
    # been defined, no shoulders must be considered for this analysis. Thus,
    # use specs' min and max as default fallback values
    warn_min = api.to_float(result_range.warn_min, specs_min)
    warn_max = api.to_float(result_range.warn_max, specs_max)
    in_shoulder = warn_min <= result <= warn_max
    return True, not in_shoulder


class ReportView(object):

    def get_registration_number(self, point):
        from Acquisition import aq_base
        if point is None:
            return u""
        getter = getattr(point, "getRegistrationNumber", None)
        if callable(getter):
            return getter() or u""
        return getattr(aq_base(point), "registration_number", None) or u""

    def get_timeseries_result(self, model, analysis):
        """Return formatted result"""
        result = model.get_formatted_result(analysis)
        formatted = format_timeseries(analysis, result)
        return formatted

    def get_timeseries_visible_columns(self, model, analysis):
        """Return the list if columns that are visible"""
        if analysis.ResultOptionsType != "timeseries":
            return []
        return [
            i for i in analysis.TimeSeriesColumns if i["ColumnHide"] != "on"
        ]

    def get_formatted_uncertainty(self, analysis):
        setup = api.get_senaite_setup()
        sciformat = int(setup.getScientificNotationReport())
        decimalmark = setup.getDecimalMark()
        uncertainty = format_uncertainty(
            analysis.instance,
            decimalmark=decimalmark,
            sciformat=sciformat,
        )
        if uncertainty:
            return "&plusmn; {}".format(uncertainty)
        return

    def get_report_images(self):
        outofrange_symbol_url = (
            "{}/++resource++bika.coa.images/outofrange.png".format(
                self.portal_url
            )
        )
        subcontracted_symbol_url = (
            "{}/++resource++bika.coa.images/subcontracted.png".format(
                self.portal_url
            )
        )
        accredited_symbol_url = (
            "{}/++resource++bika.coa.images/star.png".format(self.portal_url)
        )
        datum = {
            "outofrange_symbol_url": outofrange_symbol_url,
            "subcontracted_symbol_url": subcontracted_symbol_url,
            "accredited_symbol_url": accredited_symbol_url,
        }
        return datum

    def get_extended_report_images(self):
        outofrange_symbol_url = (
            "{}/++resource++bika.coa.images/outofrange.png".format(
                self.portal_url
            )
        )
        subcontracted_symbol_url = (
            "{}/++resource++bika.coa.images/subcontracted.png".format(
                self.portal_url
            )
        )
        accredited_symbol_url = (
            "{}/++resource++bika.coa.images/star.png".format(self.portal_url)
        )
        savcregistered_symbol_url = (
            "{}/++resource++bika.coa.images/savcregistered.png".format(
                self.portal_url
            )
        )
        blank_symbol_url = (
            "{}/++plone++bika.ui.static/assets/icons/blank.png".format(
                self.portal_url
            )
        )
        control_symbol_url = (
            "{}/++plone++bika.ui.static/assets/icons/control.png".format(
                self.portal_url
            )
        )
        datum = {
            "outofrange_symbol_url": outofrange_symbol_url,
            "subcontracted_symbol_url": subcontracted_symbol_url,
            "accredited_symbol_url": accredited_symbol_url,
            "savcregistered_symbol_url": savcregistered_symbol_url,
            "blank_symbol_url": blank_symbol_url,
            "control_symbol_url": control_symbol_url,
        }
        return datum

    def get_toolbar_logo(self):
        """Prefer the DX site logo, then custom branding, then Bika LIMS."""
        site_logo = get_site_logo()
        if site_logo:
            filename, _ = b64decode_file(site_logo)
            return "{}/@@site-logo/{}?v={}".format(
                self.portal_url, filename, get_site_logo_version(site_logo))

        logo = getUtility(IRegistry).get("senaite.toolbar_logo")
        if not logo or logo == SENAITE_LOGO:
            logo = LOGO
        return self.portal_url + logo

    def get_coa_styles(self):
        registry = getUtility(IRegistry)
        styles = {}
        try:
            ac_style = registry["senaite.coa_logo_accredition_styles"]
        except (AttributeError, KeyError):
            ac_style = {"max-height": "68px"}
        css = map(
            lambda ac_style: "{}:{};".format(*ac_style), ac_style.items()
        )
        css.append("max-width:200px;")
        styles["ac_styles"] = " ".join(css)

        try:
            logo_style = registry["senaite.coa_logo_styles"]
        except (AttributeError, KeyError):
            logo_style = {"height": "15px"}
        css = map(
            lambda logo_style: "{}:{};".format(*logo_style), logo_style.items()
        )
        styles["logo_styles"] = " ".join(css)
        return styles

    def to_localized_date(self, date):
        return self.to_localized_time(date)[:10]

    def to_custom_date(self, date):
        return date.strftime("%d-%b-%y") or ""

    def is_analysis_method_subcontracted(self, analysis):
        if analysis.Method:
            if get_method_supplier(analysis.Method):
                return True
        return False

    def get_verifier_by_analysis(self, model):
        analysis = api.get_object(model)
        actor = getTransitionUsers(analysis, "verify")
        verifier = {
            "fullname": "",
            "role": "",
            "email": "",
            "verifier": "",
            "signature": "",
            "jobtitle": "",
            "default_department": "",
        }
        if not actor:
            return verifier

        user_name = actor[0] if actor else ""
        user_obj = api.get_user(user_name)
        roles = ploneapi.user.get_roles(username=user_name)
        # date_verified = self.to_localized_time(model.getDateVerified())
        contact = api.get_user_contact(user_obj)
        if not contact:
            fullname = api.get_user_fullname(user_obj.id)
            verifier["fullname"] = fullname
            verifier["verifier"] = fullname
            return verifier

        verifier["fullname"] = contact.getFullname()
        verifier["role"] = roles[0]
        # verifier["date_verified"] =  date_verified
        verifier["email"] = contact.getEmailAddress()
        verifier["jobtitle"] = contact.getJobTitle()
        if contact.getDefaultDepartment():
            default_department = contact.getDefaultDepartment().Title()
            verifier["default_department"] = default_department
        if contact.getSalutation():
            verifier["verifier"] = "{}. {}".format(
                contact.getSalutation(), contact.getFullname()
            )
        else:
            verifier["verifier"] = "{}".format(contact.getFullname())
        if contact.getSignature():
            verifier["signature"] = "{}/Signature".format(
                contact.absolute_url()
            )

        return verifier

    def reference_definition_titles(self, samples):
        titles = []
        for sample in samples:
            qcs = sample.getQCAnalyses(["verified", "published"])
            for qc in qcs:
                if qc.getReferenceDefinition():
                    title = qc.aq_parent.Title()
                    if title not in titles:
                        titles.append(title)
        return ", ".join(titles)

    def get_analysts(self, collection):
        analyses = self.get_analyses_by(collection)
        analysts = []
        for analysis in analyses:
            analyst = self.get_analyst_by_analysis(analysis)
            if analyst in analysts:
                continue
            analysts.append(analyst)
        return analysts

    def get_analyst_by_analysis(self, analysis):
        analysis = api.get_object(analysis)
        actor = getTransitionUsers(analysis, "submit")
        analyst = {"fullname": "", "email": "", "analyst": ""}
        if not actor:
            return analyst

        user_name = actor[0] if actor else ""
        user_obj = api.get_user(user_name)
        contact = api.get_user_contact(user_obj)
        if not contact:
            return analyst

        analyst["fullname"] = contact.getFullname()
        analyst["email"] = contact.getEmailAddress()
        if contact.getSalutation():
            analyst["analyst"] = "{}. {}".format(
                contact.getSalutation(), contact.getFullname()
            )
        else:
            analyst["analyst"] = "{}".format(contact.getFullname())

        return analyst

    def get_general_resultsintepretation(self, model):
        out = model.get_resultsinterpretation()
        new_out = []
        for ri in out:
            if callable(ri["title"]) and ri["title"]() == "General":
                new_out.append(ri)
            if callable(ri["title"]) is False and ri["title"] == "General":
                new_out.append(ri)
        return new_out

    def get_legionella_analyses(self, model):
        return self.get_analyses_by(model)

    def get_incubatedfrom(self, model):
        analyses = self.get_analyses(model)
        title = "-"
        for analysis in analyses:
            if analysis.Keyword.lower() == 'legionellaincubationstart':
                title = model.get_formatted_result(analysis)
                break
        return title

    def get_legionella_analysis(self, model, title=None, keyword=None):
      """Return the analysis matching a keyword or title."""
      normalize = lambda value: "".join(
          char for char in (value or "").lower() if char.isalnum()
      )
      title = normalize(title)
      keyword = normalize(keyword)
      for analysis in self.get_analyses_by(model):
          analysis_keyword = normalize(
              api.safe_getattr(analysis, "Keyword", "")
          )
          if keyword and analysis_keyword == keyword:
              return analysis
          analysis_title = normalize(analysis.title)
          if title and analysis_title == title:
              return analysis
      return None

    def get_legionella_result(self, model, title=None, keyword=None,
                              default="-"):
      analysis = self.get_legionella_analysis(
          model, title=title, keyword=keyword
      )
      if not analysis:
          return default

      result = model.get_formatted_result(analysis)
      if result in (None, ""):
          return default
      return result

    def get_legionella_detection_limit(self, model, default="-"):
      """Return the lower detection limit for the Legionella analysis."""
      analysis = self.get_legionella_analysis(
          model, title="Legionella count", keyword="LegionellaCount"
      )
      if not analysis:
          analysis = self.get_legionella_analysis(
              model, title="Legionella Detection", keyword="LegionellaID"
          )
      if not analysis:
          return default

      return self.get_analysis_detection_limit(analysis, default=default)

    def get_analysis_detection_limit(self, analysis, default="-"):
      """Return the lower detection limit configured for an analysis."""
      if analysis.getResultType() != "numeric":
          return default

      keyword = api.safe_getattr(analysis, "Keyword", "")
      if keyword.lower() == "vtotfiltered":
          return default

      value = analysis.getLowerDetectionLimit()
      if value in (None, ""):
          return default
      return value

    def _format_date_range(self, dates, include_time=False):
      dates = sorted(filter(None, dates))
      if not dates:
          return "-"

      formatter = (
          self.to_localized_time if include_time else self.to_localized_date
      )
      first = formatter(dates[0])
      last = formatter(dates[-1])

      if first == last:
          return first
      return "{} to {}".format(first, last)

    def get_collection_date_range(self, collection, field,
                                    include_time=False):
      dates = [
          getattr(model, field, None)
          for model in collection
      ]
      return self._format_date_range(dates, include_time=include_time)

    def get_collection_analyzed_range(self, collection,
                                       include_time=False):
      """Earliest through latest result-capture datetime."""
      dates = []

      for model in collection:
          dates.extend([
              analysis.ResultCaptureDate
              for analysis in model.Analyses
              if analysis.ResultCaptureDate
          ])

      return self._format_date_range(dates, include_time=include_time)

    def get_collection_incubation_range(self, collection,
                                         include_time=False):
        """Earliest incubation start through latest incubation end."""
        starts = []
        ends = []

        for model in collection:
          for analysis in self.get_analyses(model):
              keyword = (analysis.Keyword or "").lower()

              if keyword not in (
                  "legionellaincubationstart",
                  "legionellaincubationend",
              ):
                  continue

              result = analysis.getResult()
              if not result:
                  continue

              try:
                  value = DateTime(result)
              except Exception:
                  logger.warning(
                      "Cannot parse Legionella incubation datetime: %r",
                      result,
                  )
                  continue

              if keyword == "legionellaincubationstart":
                  starts.append(value)
              else:
                  ends.append(value)

        if not starts and not ends:
          return "-"

        start = min(starts or ends)
        end = max(ends or starts)

        return self._format_date_range(
            [start, end], include_time=include_time
        )

    def get_last_analyzed_date(self, model, include_time=False):
        analyzed_to = ""
        all_dates = []
        for analysis in model.Analyses:
            date_analyzed = analysis.ResultCaptureDate
            if date_analyzed:
                all_dates.append(date_analyzed)
        all_dates.sort()
        formatter = (
            self.to_localized_time if include_time else self.to_localized_date
        )
        if len(all_dates) > 1:
            analyzed_to = formatter(all_dates[-1])
        if len(all_dates) == 1:
            analyzed_to = formatter(all_dates[0])
        return analyzed_to


class DXSetupMixin(object):
    """Expose the current Setup via the Impress template model."""

    @property
    @returns_super_model
    def setup(self):
        return api.get_senaite_setup()


class SingleReportView(DXSetupMixin, SRV, ReportView):
    """View for Bika COA Single Reports"""

    def get_items(self):
        from urlparse import urlparse, parse_qs

        referer = self.request.get_header("referer")
        parsed_url = urlparse(referer)
        query_params = parse_qs(parsed_url.query)
        items = query_params.get("items", [])
        if not items:
            return []
        items = items[0]
        return filter(api.is_uid, items.split(","))

    def get_coa_number(self, model=None):  # some coa's use the model attribute
        model = model or self.model
        items = self.get_items()
        offset = items.index(model.uid) if items and model.uid in items else 0
        return get_coa_number(model.instance, offset=offset)

    def json_dumps(self, data):
        return json.dumps(data)

    def json_loads(self, data):
        return json.loads(data)

    def get_sampler_fullname(self, model):
        obj = model.instance
        return obj.getSampler()

    def get_formatted_date(self, analysis):
        result = analysis.ResultCaptureDate
        if result:
            return result.strftime("%Y-%m-%d")
        return ""

    def get_result_capture_date(self, analysis):
        result = analysis.ResultCaptureDate
        if result:
            return result.strftime("%d-%b-%y")
        return ""

    def is_analysis_accredited(self, analysis):
        if analysis.Accredited:
            return True
        return False

    def get_day_month_year_format(self, date):
        return date.strftime("%d-%b-%y")

    def sex_mapping(self, sex):
        sex_dict = {"m": "male", "f": "female"}
        return sex_dict.get(sex)

    def output_sex_and_age(self, model):
        age = model.getAgeYmd()
        sex = model.getSex()
        sex = self.sex_mapping(sex)
        return age + " " + sex

    def get_batch_labels(self, model):
        batch = model.Batch
        batch_labels = batch.BatchLabels
        return ", ".join([i.title for i in batch_labels])

    def get_sample_methods(self, model):
        analyses = self.get_analyses_by(model)
        methods = [x.Method for x in analyses if x.Method]
        unique_methods = {m.Title(): m for m in methods}.values()
        sorted_methods = sorted(unique_methods, key=lambda m: m.Title())
        title_description_pair = []
        for method in sorted_methods:
            title = method.Title()
            description = method.Description()
            title_description_pair.append("{0} {1}".format(title, description))
        return title_description_pair

    def get_methods_instructions(self, model):
        analyses = self.get_analyses_by(model)
        methods = [
            x.Method
            for x in analyses
            if x.Method and x.Title().startswith("Legionella")
        ]
        unique_methods = {m.Title(): m for m in methods}.values()
        sorted_methods = sorted(unique_methods, key=lambda m: m.Title())
        instructions = []
        for method in sorted_methods:
            instruction = method.getInstructions()
            instructions.append(instruction)
        return instructions

    def get_date_analysed(self, sample):
        from_date = ""
        to_date = ""
        analyses = self.get_analyses_by(sample)
        all_dates = []
        for analysis in analyses:
            date_captured = analysis.ResultCaptureDate
            if date_captured:
                all_dates.append(date_captured)
        all_dates.sort()
        if len(all_dates) > 0:
            from_date = all_dates[0].strftime("%d-%b-%y")
            to_date = all_dates[-1].strftime("%d-%b-%y")
        return [from_date, to_date]

    def get_mix_design(self, model):
        batch = model.Batch
        if batch:
            return batch.get_mix_design()
        return

    def get_mix_design_concrete(self, model):
        mix_design = self.get_mix_design(model)
        if not mix_design:
            return None
        query = {
            "portal_type": "MixDesignConcrete",
            "path": {
                "query": api.get_path(mix_design),
            },
        }
        brains = api.search(query, SETUP_CATALOG)

        # Don't display concrete tables when creating a mortar mix
        mix_type = api.get_object_by_uid(mix_design.mix_type).title
        if mix_type != "Concrete":
            return None

        if len(brains) == 1:
            return api.get_object(brains[0])

    def get_mix_design_mortar_paste(self, model):
        mix_design = self.get_mix_design(model)
        if not mix_design:
            return None
        query = {
            "portal_type": "MixDesignMortarPaste",
            "path": {
                "query": api.get_path(mix_design),
            },
        }
        brains = api.search(query, SETUP_CATALOG)

        # Don't display mortar tables when creating a concrete mix
        mix_type = api.get_object_by_uid(mix_design.mix_type).title
        if mix_type not in ["Mortar", "Paste"]:
            return None

        if len(brains) == 1:
            return api.get_object(brains[0])

    def get_mix_type(self, model):
        mix_design = self.get_mix_design(model)
        mix_type = mix_design.mix_type
        if not mix_type:
            return
        mix_type_obj = api.get_object_by_uid(mix_type)
        return mix_type_obj.title

    def get_mix_material_amounts(self, model):
        uids = self.get_mix_material_amount_uids(model)
        if not uids:
            return []
        mix_material_amount_objs = [api.get_object_by_uid(x) for x in uids]
        return mix_material_amount_objs

    def get_mix_material_amount_uids(self, model):
        mix_design = self.get_mix_design(model)
        if not mix_design:
            return
        mix_material_amount_uids = mix_design.mix_materials
        if mix_material_amount_uids:
            return mix_material_amount_uids
        return

    def get_mix_material_row_data(self, model):
        row_data = []
        mix_material_amount_objs = self.get_mix_material_amounts(model)
        mix_material_objs = [
            api.get_object_by_uid(x.mix_material)
            for x in mix_material_amount_objs
        ]
        for row_num, mix_mat_amount in enumerate(mix_material_amount_objs):

            mat_type_uid = mix_material_objs[row_num].material_type
            mat_type = ""
            if mat_type_uid:
                mat_type_obj = api.get_object_by_uid(mat_type_uid[0])
                mat_type_url = mat_type_obj.absolute_url()
                mat_type = [mat_type_obj.title, mat_type_url]

            mat_class = ""
            if mat_type:
                mat_class_uid = mat_type_obj.material_class
                if mat_class_uid:
                    mat_class_obj = api.get_object_by_uid(mat_class_uid[0])
                    mat_class_url = mat_class_obj.absolute_url()
                    mat_class = [mat_class_obj.title, mat_class_url]

            title = mix_material_objs[row_num].title
            mix_material_url = mix_material_objs[row_num].absolute_url()
            mix_material_title = [title, mix_material_url]

            specific_gravity = mix_material_objs[row_num].specific_gravity
            amount = mix_mat_amount.amounts
            row_data.append(
                [
                    mat_class,
                    mat_type,
                    mix_material_title,
                    specific_gravity,
                    amount,
                ]
            )
        return row_data

    def split_categories(self, model):
        ans = self.get_analyses_by(model)
        analyses = filter(lambda a: a.getResultType() != "timeseries", ans)
        categories = []
        for analysis in analyses:
            if analysis.Category not in categories:
                categories.append(analysis.Category)
        total = len(analyses)
        half = total / 2

        col1, col2 = [], []
        count = 0

        for cat in categories:
            category = {"title": cat.title}
            analyses = self.get_analyses_by(model, category=cat)
            category["analyses"] = analyses
            if count + len(analyses) <= half:
                col1.append(category)
                count += len(analyses)
            else:
                col2.append(category)

        return col1, col2

    def split_categories_qc(self, sample):
        analyses = sample.getQCAnalyses(["verified", "published"])
        categories = []
        for analysis in analyses:
            category = analysis.getCategory()
            if category not in categories:
                categories.append(category)

        total = len(analyses)
        half = total / 2

        col1, col2 = [], []
        count = 0

        for cat in categories:
            category = {"title": cat.title}
            cats = []
            if len(categories) == 1 and len(analyses) < 10:
                category["analyses"] = analyses
                col1.append(category)
                return col1, col2
        for cat in categories:
            category = {"title": cat.title}
            cats = []
            for an in analyses:
                if an.getCategory().title == cat.title:
                    cats.append(an)
            category["analyses"] = cats
            if count + len(cats) <= half:
                col1.append(category)
                count += len(cats)
            else:
                col2.append(category)

        return col1, col2

    def convert_units(self, analysis, value):
        if not value:
            return ""
        calc = analysis.getCalculation()
        if not calc:
            return ""

        interim_fields = ""
        # formula = calc.getFormula()
        formula = calc.getConversionFormula()
        if not formula:
            sc = api.get_tool(SETUP_CATALOG)
            brains = sc(portal_type="Calculation", title=calc.Title())
            if len(brains) != 1:
                return ""
            formula = brains[0].getObject().getConversionFormula()
            interim_fields = brains[0].getObject().getConversionInterimFields()
        if not formula:
            return ""

        if not interim_fields:
            interim_fields = calc.getConversionInterimFields()
            if len(interim_fields) != 1:
                return ""

        keyword = interim_fields[0].get("keyword", "")
        # Replace placeholder with actual number
        word = "[{}]".format(keyword)
        expr = formula.replace(word, str(value))

        # Scientific notation?
        # Get the default precision for scientific notation
        setup = api.get_senaite_setup()
        sciformat = int(setup.getScientificNotationReport())
        threshold = analysis.getExponentialFormatPrecision()
        precision = analysis.getPrecision()
        result = eval(expr)
        if result == 0:
            return str(result)
        formatted = _format_decimal_or_sci(
            result, precision, threshold, sciformat
        )
        return formatted

    def convert_inverse_units(self, analysis, value):
        if not value:
            return ""
        calc = analysis.getCalculation()
        if not calc:
            return ""

        interim_fields = ""
        formula = calc.getInverseFormula()
        if not formula:
            sc = api.get_tool(SETUP_CATALOG)
            brains = sc(portal_type="Calculation", title=calc.Title())
            if len(brains) != 1:
                return ""
            formula = brains[0].getObject().getInverseFormula()
            interim_fields = brains[0].getObject().getConversionInterimFields()
        if not formula:
            return ""

        if not interim_fields:
            interim_fields = calc.getConversionInterimFields()

        for interim_field in interim_fields:
            keyword = interim_field.get("keyword", "")
            # Replace placeholder with actual number
            word = '[{}]'.format(keyword)
            expr = formula.replace(word, str(value))

        # Scientific notation?
        # Get the default precision for scientific notation
        setup = api.get_senaite_setup()
        sciformat = int(setup.getScientificNotationReport())
        threshold = analysis.getExponentialFormatPrecision()
        precision = analysis.getPrecision()
        result = eval(expr)
        if result == 0:
            return str(result)
        formatted = _format_decimal_or_sci(
            result, precision, threshold, sciformat)
        return formatted

    def get_converted_specs(self, analysis):
        specs = analysis.getResultsRange()
        calc = analysis.getCalculation()
        is_report = self.get_result_variables(analysis)
        if specs.get('min', None) and calc and is_report:
            specs["min"] = \
                self.convert_inverse_units(analysis, specs.get('min', None))
        if specs.get('max', None) and calc and is_report:
            specs["max"] = \
                self.convert_inverse_units(analysis, specs.get('max', None))

        # get the min operator
        min_operator = specs.get("min_operator") or ""
        min_operator = MIN_OPERATORS.getValue(min_operator, default=">")

        # get the max operator
        max_operator = specs.get("max_operator") or ""
        max_operator = MAX_OPERATORS.getValue(max_operator, default="<")

        fs = ""
        if specs.get("min", None) and specs.get("max", None):
            fs = "%s - %s" % (specs["min"], specs["max"])
        elif specs.get("min", None):
            fs = "%s" % (specs["min"])
        elif specs.get("max", None):
            fs = "%s" % (specs["max"])
        return "[{}]".format(
            formatDecimalMark(fs, analysis.aq_parent.getDecimalMark())
        )

    def get_millreport_address(self, location):
        address_lst1 = []
        address = location.getAddress()[0].get("address")
        if address:
            address_lst1.append(address)
        city = location.getAddress()[0].get("city")
        if city:
            address_lst1.append(city)

        address_lst2 = []
        country = location.getAddress()[0].get("country")
        if country:
            address_lst2.append(country)
        zipc = location.getAddress()[0].get("zip")
        if zipc:
            address_lst2.append(zipc)
        address1 = ", ".join(address_lst1)
        address2 = ", ".join(address_lst2)
        return [address1, address2]

    def get_millreport_supplier_address(self, supplier):
        address_lst = []
        address = supplier.address[0]
        if address.get("address"):
            address_lst.append(address["address"])
        if address.get("city"):
            address_lst.append(address["city"])
        address_lst2 = []
        if address.get("country"):
            address_lst2.append(address["country"])
        if address.get("zip"):
            address_lst2.append(address["zip"])
        address1 = ", ".join(address_lst)
        address2 = ", ".join(address_lst2)
        return [address1, address2]

    def can_plot(self, model):
        """Returns True/False if the graph can be plotted"""
        can_plot = False
        analyses = get_timeseries_analyses(model)
        for obj in analyses:
            if not hasattr(obj, "TimeSeriesColumns"):
                continue

            for col in obj.TimeSeriesColumns:
                if not col.get("ColumnHide"):
                    can_plot = True
                    break

            if can_plot:
                break

        return can_plot


class MultiReportView(DXSetupMixin, MRV, ReportView):
    """View for Bika COA Multi Reports"""

    def __init__(self, collection, request):
        logger.info(
            "MultiReportView::__init__:collection={}".format(collection)
        )
        super(MultiReportView, self).__init__(collection, request)
        self.collection = collection
        self.request = request

    def json_dumps(self, data):
        return json.dumps(data)

    def json_loads(self, data):
        return json.loads(data)

    def get_coa_number(self):
        return get_coa_number(self.collection[0].instance)

    def get_pages(self, options):
        if options.get("orientation", "") == "portrait":
            num_per_page = 4
        elif options.get("orientation", "") == "landscape":
            num_per_page = 7
        else:
            logger.error("get_pages: orientation unknown")
            num_per_page = 5
        logger.info(
            "get_pages: col len = {}; num_per_page = {}".format(
                len(self.collection), num_per_page
            )
        )
        pages = []
        new_page = []
        for idx, col in enumerate(self.collection):
            if idx % num_per_page == 0:
                if len(new_page):
                    pages.append(new_page)
                    logger.info("New page len = {}".format(len(new_page)))
                new_page = [col]
                continue
            new_page.append(col)

        if len(new_page) > 0:
            pages.append(new_page)
            logger.info("Last page len = {}".format(len(new_page)))
        return pages

    def chunk_list(self, items, size):
        chunks = []
        for i in range(0, len(items), size):
            chunk = list(items[i:i + size])
            # if len(chunk) < size:
            #     chunk += [""] * (size - len(chunk))
            chunks.append(chunk)
        return chunks

    def get_analyses_by_category(self, model_or_collection):
        """Groups the Analyses by their Category exclude hidden analyses
        """
        analyses = self.get_analyses_by(model_or_collection)
        return self.group_items_by("Category", analyses)

    def get_category_pdf_tables(self, num_per_page=10):
        """
        Build PDF-ready folded tables per category.

        Returns:
            [
                {
                    "category": <category model>,
                    "tables": [
                        {
                            "table": [
                                [header row...],
                                [sample row...],
                                [sample row...],
                            ],
                            "table_width": "255mm",
                        },
                        ...
                    ]
                },
                ...
            ]
        """
        categories = self.get_analyses_by_category(self.collection)
        blocks = []

        fixed_headers = [
            "Pool ID",
            "Sample Name",
            "Lot/Batch Number",
            "Pond",
            "Species",
            "Specimen",
        ]

        for category, analyses in categories.items():
            sample_map = OrderedDict()

            # sample -> {analysis short title: formatted result}
            for analysis in analyses:
                sample = analysis.aq_parent

                if sample not in sample_map:
                    sample_map[sample] = {}

                keyword = getattr(analysis, "ShortTitle", "") or ""
                result = SM(sample).get_formatted_result(analysis)
                sample_map[sample][keyword] = result

            # Analysis headers in first-seen order
            analysis_names = []
            seen = set()
            for analysis in analyses:
                keyword = getattr(analysis, "ShortTitle", "") or ""
                if keyword and keyword not in seen:
                    seen.add(keyword)
                    analysis_names.append(keyword)

            analysis_pages = self.chunk_list(analysis_names, num_per_page)
            table_datas = []

            for analysis_page in analysis_pages:
                headers = fixed_headers + analysis_page
                table_data = [headers]

                for sample, results_map in sample_map.items():
                    batch = sample.getBatch()
                    client_batch_id = batch.getClientBatchID() if batch else ""
                    sample_pool_id = getattr(sample, "PoolID", "") or ""
                    pool_id = "{} {}".format(client_batch_id, sample_pool_id).strip()

                    client_sample_id = sample.getClientSampleID() or ""
                    lot = getattr(sample, "Lot", "") or ""
                    pond = sample.getSamplePointTitle() or "N/A"

                    species = ""
                    if getattr(sample, "Species", None):
                        species_obj = api.get_object_by_uid(sample.Species)
                        species = species_obj.Title() if species_obj else ""

                    specimen = sample.getSampleTypeTitle() or ""

                    row = [
                        pool_id,
                        client_sample_id,
                        lot,
                        pond,
                        species,
                        specimen,
                    ]

                    row.extend([results_map.get(name, "N/A") for name in analysis_page])
                    table_data.append(row)

                table_width_mm = 116 + (len(analysis_page) * 14.2)
                table_width = "{}mm".format(table_width_mm)

                table_datas.append({
                    "table": table_data,
                    "table_width": table_width,
                })

            blocks.append({
                "category": category,
                "tables": table_datas,
            })

        return blocks

    def get_pages_awtc(self, options):
        if options.get("orientation", "") == "portrait":
            num_per_page = 5
        elif options.get("orientation", "") == "landscape":
            num_per_page = 8
        else:
            logger.error("get_pages: orientation unknown")
            num_per_page = 5
        logger.info(
            "get_pages: col len = {}; num_per_page = {}".format(
                len(self.collection), num_per_page
            )
        )
        pages = []
        new_page = []
        for idx, col in enumerate(self.collection):
            if idx % num_per_page == 0:
                if len(new_page):
                    pages.append(new_page)
                    logger.info("New page len = {}".format(len(new_page)))
                new_page = [col]
                continue
            new_page.append(col)

        if len(new_page) > 0:
            pages.append(new_page)
            logger.info("Last page len = {}".format(len(new_page)))
        return pages

    def get_common_row_data(self, collection, poc, category):
        model = collection[0]
        analyses = self.get_analyses_by(collection, poc=poc, category=category)
        common_data = []
        for analysis in analyses:
            datum = [
                analysis.Title(),
                "-",
                model.get_formatted_unit(analysis),
                "-",
                "",
            ]
            verifier = self.get_verifier_by_analysis(analysis)
            datum[4] = verifier.get("verifier", "-")
            if analysis.Method:
                datum[1] = analysis.Method.Title()
            instruments = analysis.getAnalysisService().getInstruments()
            # TODO: Use getInstruments
            instr_list = []
            if instruments:
                for i, instrument in enumerate(instruments):
                    title = instrument.Title()
                    if title in instr_list:
                        continue
                    instr_list.append(title)
                datum[3] = " ".join(instr_list)
            common_data.append(datum)
        unique_data = self.uniquify_items(common_data)
        return unique_data

    def get_common_row_data_updated(self, collection, poc, category):
        """A version of get_common_row_data that includes
        the accreditation icon and verifier column"""
        model = collection[0]
        analyses = self.get_analyses_by(collection, poc=poc, category=category)
        common_data = []
        for analysis in analyses:
            datum = [
                analysis.Title(),
                "-",
                model.get_formatted_unit(analysis),
                "-",
                False,
                "",
            ]
            verifier = self.get_verifier_by_analysis(analysis)
            datum[4] = self.is_analysis_accredited(analysis)
            datum[5] = verifier.get("verifier", "-")
            if analysis.Method:
                datum[1] = analysis.Method.Title()
            instruments = analysis.getAnalysisService().getInstruments()
            # TODO: Use getInstruments
            instr_list = []
            if instruments:
                for i, instrument in enumerate(instruments):
                    title = instrument.Title()
                    if title in instr_list:
                        continue
                    instr_list.append(title)
                datum[3] = " ".join(instr_list)
            common_data.append(datum)
        unique_data = self.uniquify_items(common_data)
        return unique_data

    # ---------------------------------- Z labs start ------------------------
    def get_methods_data(self, collection):
        analyses = self.get_analyses_by(collection)
        methods = {}
        for analysis in analyses:
            if analysis.Method:
                if analysis.Method.Title() not in methods.keys():
                    methods[analysis.Method.Title()] = [
                        analysis.Method.Title(),
                        analysis.Title(),
                        analysis.Method.description,
                    ]
                elif (
                    analysis.Title() not in methods[analysis.Method.Title()][1]
                ):
                    methods[analysis.Method.Title()][1] = (
                        methods[analysis.Method.Title()][1]
                        + ", "
                        + analysis.Title()
                    )
        return methods

    def get_zlabs_formatting(self, samples):
        analysis_services, body = self.get_zlabs_body()
        extra_column = False
        sample_data = self.get_zlabs_analysis_request(
            samples, analysis_services, extra_column
        )
        if sample_data:
            removal_keys = self.get_index_of_columns_to_be_removed(sample_data)
        body, sample_data = self.remove_empty_services(
            body, sample_data, removal_keys
        )
        return [body, sample_data]

    def get_zlabs_body(self):
        eligible_analysis_services = (
            api.get_bika_setup().bika_analysisservices.values()
        )
        analysis_Ids_list = ["Analysis"]
        methods_list = ["Method"]
        unit_list = ["Unit"]
        final_body_rows = []

        for analysis_service in eligible_analysis_services:
            if analysis_service.getMethod():
                methods_list.append(analysis_service.getMethod().Title())
            else:
                methods_list.append("")
            if self.is_analysis_accredited(analysis_service):
                analysis_Ids_list.append(
                    analysis_service.Title() + "accredited"
                )
            else:
                analysis_Ids_list.append(analysis_service.Title())
            unit_list.append(analysis_service.getUnit())

        final_body_rows = [
            analysis_Ids_list,
            methods_list,
            unit_list,
        ]
        return eligible_analysis_services, final_body_rows

    def zlabs_is_accredited(self, service_title):
        if "accredited" in service_title:
            return [True, service_title.replace("accredited", "")]
        return [False, service_title]

    def get_zlabs_analysis_request(
        self, samples, analysis_services, extra_column
    ):
        sorted_samples = sorted(samples, key=lambda x: x.ClientSampleID)
        sample_data = []
        sample_analyses, sample_analyses_ids = self.get_sample_analyses(
            sorted_samples
        )
        # The first entry is the sample and
        # the rest are the analyses of those samples
        for indx, sample in enumerate(sample_analyses):
            sample_results = [sample[0].ClientSampleID]
            if extra_column:
                sample_results.append(sample[0].id)
            for analysis_service in analysis_services:
                if analysis_service.getKeyword() in sample_analyses_ids[indx]:
                    sample_results.append(
                        sample[
                            sample_analyses_ids[indx].index(
                                analysis_service.getKeyword()
                            )
                        ].getFormattedResult(html=False)
                    )
                else:
                    sample_results.append("")
            sample_data.append(sample_results)
        return sample_data

    def get_index_of_columns_to_be_removed(self, sample_data):
        removal_keys = []
        for indx in range(len(sample_data[0])):
            if indx > 0:
                column = [i[indx] for i in sample_data if len(i) > 1]
                if all("" == s or s is None for s in column):
                    removal_keys.append(indx)
        return removal_keys

    def remove_empty_services(self, body, analyses, removal_keys):
        sorted_removal_keys = sorted(removal_keys, reverse=True)
        for indx, item in enumerate(analyses):
            if len(item) > 1:
                for rem_key in sorted_removal_keys:
                    analyses[indx].pop(rem_key)
        for indx2, item2 in enumerate(body):
            if len(item2) > 1:
                for rem_key in sorted_removal_keys:
                    body[indx2].pop(rem_key)
        return body, analyses

    def get_sample_analyses(self, samples):
        all_samples_with_analyses = []
        all_sample_ids = []
        for sample in samples:
            sample_analyses = sample.Analyses
            sample_analyses.insert(0, sample)
            all_samples_with_analyses.append(sample_analyses)
            all_sample_ids.append([i.get("id") for i in sample_analyses])
        return all_samples_with_analyses, all_sample_ids

    def get_verified_dates(self, samples):
        verified_from = ""
        verified_to = ""
        all_dates = []
        for sample in samples:
            date_verified = sample.getDateVerified()
            if date_verified:
                all_dates.append(date_verified)
        all_dates.sort()
        if len(all_dates) > 1:
            verified_from = self.to_localized_date(all_dates[0])
            verified_to = self.to_localized_date(all_dates[-1])
        if len(all_dates) == 1:
            verified_from = self.to_localized_date(all_dates[0])
            verified_to = self.to_localized_date(all_dates[0])
        return [verified_from, verified_to]

    def get_analyzed_dates(self, samples):
        analyzed_from = ""
        analyzed_to = ""
        all_dates = []
        for sample in samples:
            for analysis in sample.Analyses:
                date_analyzed = analysis.ResultCaptureDate
                if date_analyzed:
                    all_dates.append(date_analyzed)
        all_dates.sort()
        if len(all_dates) > 1:
            analyzed_from = all_dates[0].strftime("%d/%m/%Y")
            analyzed_to = all_dates[-1].strftime("%d/%m/%Y")
        if len(all_dates) == 1:
            analyzed_from = all_dates[0].strftime("%d/%m/%Y")
            analyzed_to = all_dates[0].strftime("%d/%m/%Y")
        return [analyzed_from, analyzed_to]

    def within_uncertainty(self, result, min, max):
        try:
            float_result = float(result)
        except ValueError:
            float_result = None
        try:
            float_min = float(min)
        except ValueError:
            float_min = None
        try:
            float_max = float(max)
        except ValueError:
            float_max = None
        if all(
            res is not None for res in [float_result, float_min, float_max]
        ):
            if float_result >= float_min and float_result <= float_max:
                return "Pass"
        return "Fail"

    def qc_analyses_data(self, qc):
        analysis_service_uid = qc.getAnalysisService().UID()
        ref_results = qc.getReferenceResults()
        for res in ref_results:
            if analysis_service_uid in res.values():
                result = res.get("result")
                min = res.get("min")
                max = res.get("max")
                return [result, min, max]
        return ["", "", ""]

    def is_qc_data(self, collection):
        is_data = False
        for sample in collection:
            qcs = sample.getQCAnalyses(["verified", "published"])
            if qcs:
                is_data = True
                break
        return is_data

    def get_qcs(self, collection):
        qc_ids = []
        qcs = []
        for sample in collection:
            qc_analyses = sample.getQCAnalyses(["verified", "published"])
            for qc in qc_analyses:
                qc_id = qc.getReferenceAnalysesGroupID()
                if qc_id not in qc_ids:
                    qc_ids.append(qc_id)
                    qcs.append(qc)
        items = sorted(qcs, key=attrgetter("title", "ReferenceAnalysesGroupID"))
        return items

    def get_qc_data(self, qc):
        if IDuplicateAnalysis.providedBy(qc):
            an_type = "d"
            img_name = "duplicate.png"
        else:
            an_type = qc.getReferenceType()
            img_name = an_type == "c" and "control.png" or "blank.png"
        icon = "{}/++plone++bika.ui.static/assets/icons/{}"
        icon_url = icon.format(self.portal_url, img_name)

        ref_result = qc.getResultsRange()
        method_title = qc.getMethod().Title() if qc.getMethod() else ""
        instr_title = qc.getInstrument().Title() if qc.getInstrument() else ""
        analyst = api.get_user_fullname(qc.getAnalyst())
        data = {"icon": icon_url,
                "method": method_title,
                "instrument": instr_title,
                "analyst": analyst,
                "min": ref_result.get("min"),
                "max": ref_result.get("max"),
                "qc_id": qc.getReferenceAnalysesGroupID(),
                }
        return data

    def is_unique_qc(self, qc):
        if len(qc_list) == 0:
            qc_list.append(qc)
        else:
            if qc in qc_list:
                return False
            else:
                qc_list.append(qc)
        return True

    def get_date_string(self, num_date):
        return (
            str(num_date.day())
            + " "
            + num_date.Month()
            + " "
            + str(num_date.year())
        )

    # ----------zlabs end-------------------------------------------------

    # -----------------------Imx begin---------------------------------------

    def get_common_row_data_imex(self, collection, poc, category, spec):
        """A version of get_common_row_data for Imex"""
        model = collection[0]
        analyses = self.get_analyses_by(collection, poc=poc, category=category)
        common_data = []
        for analysis in analyses:
            datum = [
                analysis.Title(),
                "-",
                model.get_formatted_unit(analysis),
                "-",
                False,
                "",
                "",
                "",
                "",
            ]
            verifier = self.get_verifier_by_analysis(analysis)
            datum[4] = self.is_analysis_accredited(analysis)
            if spec:
                for result_range in spec.getResultsRange():
                    if result_range.get("keyword") == analysis.Keyword:
                        min_val = result_range.get("min")
                        max_val = result_range.get("max")
                        datum[5] = "{0} - {1}".format(min_val, max_val)
            datum[6] = analysis.LowerDetectionLimit
            datum[7] = verifier.get("verifier", "-")
            if analysis.Method:
                datum[1] = analysis.Method.Title()
            instruments = analysis.getAnalysisService().getInstruments()
            # TODO: Use getInstruments
            instr_list = []
            if instruments:
                for i, instrument in enumerate(instruments):
                    title = instrument.Title()
                    if title in instr_list:
                        continue
                    instr_list.append(title)
                datum[3] = " ".join(instr_list)
            common_data.append(datum)
        unique_data = self.uniquify_items(common_data)
        return unique_data

    def get_pages_imex(self, options):
        if options.get("orientation", "") == "portrait":
            num_per_page = 3
        elif options.get("orientation", "") == "landscape":
            num_per_page = 5
        else:
            logger.error("get_pages: orientation unknown")
            num_per_page = 4
        logger.info(
            "get_pages: col len = {}; num_per_page = {}".format(
                len(self.collection), num_per_page
            )
        )
        pages = []
        new_page = []
        for idx, col in enumerate(self.collection):
            if idx % num_per_page == 0:
                if len(new_page):
                    pages.append(new_page)
                    logger.info("New page len = {}".format(len(new_page)))
                new_page = [col]
                continue
            new_page.append(col)

        if len(new_page) > 0:
            pages.append(new_page)
            logger.info("Last page len = {}".format(len(new_page)))
        return pages

    def is_spec_unique(self, collection=None):
        specs = []
        for sample in collection:
            spec = sample.Specification
            pub_spec = sample.PublicationSpecification
            specs.append(pub_spec or spec)
        return len(set(specs)) == 1

    def is_verifier_unique(self, collection=None):
        analysis_verifiers = {}
        different_verifiers = []
        analyses = self.get_analyses_by(collection)
        for analysis in analyses:
            kw = analysis.Keyword
            verifier = self.get_verifier_by_analysis(analysis).get("verifier")
            if kw not in analysis_verifiers.keys():
                analysis_verifiers[kw] = [verifier]
            else:
                if verifier not in analysis_verifiers.get(kw):
                    analysis_verifiers[kw].append(verifier)
        for pair in analysis_verifiers.items():
            if len(pair[1]) > 1:
                different_verifiers.append(pair[0])
        if len(different_verifiers) == 0:
            return [True, different_verifiers]
        else:
            all_keywords = ""
            for names in different_verifiers:
                all_keywords = all_keywords + names + ", "
            return [False, all_keywords]

    # -----------------------Imx end-----------------------------------------

    # ------------------------GHill begin-------------------------------------

    def get_pages_long_names(self, options):
        if options.get("orientation", "") == "portrait":
            num_per_page = 4
        elif options.get("orientation", "") == "landscape":
            num_per_page = 7
        else:
            logger.error("get_pages: orientation unknown")
            num_per_page = 4
        logger.info(
            "get_pages: col len = {}; num_per_page = {}".format(
                len(self.collection), num_per_page
            )
        )
        pages = []
        new_page = []
        for idx, col in enumerate(self.collection):
            if idx % num_per_page == 0:
                if len(new_page):
                    pages.append(new_page)
                    logger.info("New page len = {}".format(len(new_page)))
                new_page = [col]
                continue
            new_page.append(col)

        if len(new_page) > 0:
            pages.append(new_page)
            logger.info("Last page len = {}".format(len(new_page)))
        return pages

    def get_received_dates(self, samples):
        earliest_creation_date = ""
        all_dates = []
        for sample in samples:
            date_received = sample.getDateReceived()
            all_dates.append(date_received)
        all_dates.sort()
        if len(all_dates) > 0:
            earliest_creation_date = self.to_localized_date(all_dates[0])
        else:
            return None
        return earliest_creation_date

    def get_common_row_data_green(self, collection, poc, category):
        model = collection[0]
        analyses = self.get_analyses_by(collection, poc=poc, category=category)
        common_data = []
        for analysis in analyses:
            datum = [
                analysis.Title(),
                "-",
                model.get_formatted_unit(analysis),
                "-",
                False,
                False,
                False,
                "-",
            ]
            if analysis.Method:
                datum[1] = analysis.Method.Title()
            datum[4] = self.is_analysis_accredited(analysis)
            datum[5] = self.is_analysis_method_subcontracted(analysis)
            datum[6] = self.is_analysis_method_savcregistered(analysis)
            verifier = self.get_verifier_by_analysis(analysis)
            datum[7] = verifier.get("verifier", "-")
            instruments = analysis.getAnalysisService().getInstruments()
            # TODO: Use getInstruments
            instr_list = []
            if instruments:
                for i, instrument in enumerate(instruments):
                    title = instrument.Title()
                    if title in instr_list:
                        continue
                    instr_list.append(title)
                datum[3] = " ".join(instr_list)
            common_data.append(datum)
        unique_data = self.uniquify_items(common_data)
        return unique_data

    def get_common_row_data_green_dalrrd(self, collection, poc, category):
        model = collection[0]
        analyses = self.get_analyses_by(collection, poc=poc, category=category)
        common_data = []
        for analysis in analyses:
            if analysis.getSortKey():
                datum = [
                    analysis.Title(),
                    "-",
                    model.get_formatted_unit(analysis),
                    "-",
                    False,
                    False,
                    False,
                    "-",
                ]
                if analysis.Method:
                    datum[1] = analysis.Method.Title()
                datum[4] = self.is_analysis_accredited(analysis)
                datum[5] = self.is_analysis_method_subcontracted(analysis)
                datum[6] = self.is_analysis_method_savcregistered(analysis)
                verifier = self.get_verifier_by_analysis(analysis)
                datum[7] = verifier.get("verifier", "-")
                instruments = analysis.getAnalysisService().getInstruments()
                # TODO: Use getInstruments
                instr_list = []
                if instruments:
                    for i, instrument in enumerate(instruments):
                        title = instrument.Title()
                        if title in instr_list:
                            continue
                        instr_list.append(title)
                    datum[3] = " ".join(instr_list)
                common_data.append(datum)
        unique_data = self.uniquify_items(common_data)
        return unique_data

    def get_datetime_string(self, num_date):
        return (
            str(num_date.day())
            + " "
            + num_date.Month()
            + " "
            + str(num_date.year())
            + " "
            + str(num_date.Time()[:5])
        )

    # ------------------------GHill end---------------------------------------

    # ------------------------Hydro begin-------------------------------------
    def get_common_row_data_hydro(self, collection, poc, category):
        model = collection[0]
        analyses = self.get_analyses_by(collection, poc=poc, category=category)
        common_data = []
        for analysis in analyses:
            datum = [
                analysis.Title(),
                "-",
                model.get_formatted_unit(analysis),
                "-",
                False,
                "-",
            ]
            if analysis.Method:
                datum[1] = analysis.Method.Title()
            datum[4] = self.is_analysis_method_subcontracted(analysis)
            verifier = self.get_verifier_by_analysis(analysis)
            datum[5] = verifier.get("verifier", "-")
            instruments = analysis.getAnalysisService().getInstruments()
            # TODO: Use getInstruments
            instr_list = []
            if instruments:
                for i, instrument in enumerate(instruments):
                    title = instrument.Title()
                    if title in instr_list:
                        continue
                    instr_list.append(title)
                datum[3] = " ".join(instr_list)
            common_data.append(datum)
        unique_data = self.uniquify_items(common_data)
        return unique_data

    def get_formatted_specs_hydro(self, model, analysis):
        specs = analysis.getResultsRange()
        fs = ""
        precision = analysis.getPrecision()
        if not precision:
            precision = 0
        precision_formatting = "{:." + str(precision) + "f}"
        if specs.get("min", None) and specs.get("max", None):
            min_val = precision_formatting.format(float(specs["min"]))
            max_val = precision_formatting.format(float(specs["max"]))
            fs = "(%s - %s)" % (min_val, max_val)
        elif specs.get("min", None):
            min_val = precision_formatting.format(float(specs["min"]))
            fs = "> %s" % min_val
        elif specs.get("max", None):
            max_val = precision_formatting.format(float(specs["max"]))
            fs = "< %s" % max_val
        return formatDecimalMark(fs, model.decimal_mark)

    def dates_sampled_same_day(self, collection=None):
        datetimes = [i.DateSampled for i in collection]
        dates = [v.Date() for v in datetimes]
        return len(set(dates)) == 1

    def verified_on_same_day(self, collection=None):
        datetimes = [i.getDateVerified() for i in collection]
        dates_verified = [v.Date() if v else None for v in datetimes]
        return len(set(dates_verified)) == 1

    def published_on_same_day(self, collection=None):
        datetimes = [i.getDatePublished() for i in collection]
        dates_published = [v.Date() if v else None for v in datetimes]
        return len(set(dates_published)) == 1

    def dates_received_same_day(self, collection=None):
        datetimes = [i.DateReceived for i in collection]
        dates = [v.Date() for v in datetimes]
        return len(set(dates)) == 1

    def is_orientation_landscape(self, options):
        orientation = options.get("orientation", None)
        template = options.get("report_options", {}).get("template", None)
        if not template:
            template = api.get_registry_record(
                "senaite.impress.default_template"
            )
        hydro_template = "bika.coa:HydroChem2025"
        if orientation == "landscape" and hydro_template in template:
            return True
        return False

    def is_last_sample(self, models, model):
        index = models.index(model)
        models_length = len(models)
        if index == models_length - 1:
            return True
        else:
            return False

    def same_sample_point_location(self, collection=None):
        sample_point_locations = [
            i.getSamplePointLocation() for i in collection
        ]
        return len(set(sample_point_locations)) == 1

    def meets_hydrochem_conditions(self, collection=None, **kwargs):
        if not self.same_sample_point_location(collection):
            return False
        if not self.verified_on_same_day(collection):
            return False
        if not self.published_on_same_day(collection):
            return False
        if not self.is_orientation_landscape(kwargs):
            return False
        return True

    def hydro_get_poc_title(self, poc, analyses_by_poc):
        poc_title = self.points_of_capture.get(poc)
        if poc_title:
            poc_title = poc_title.replace("Analyses", "Results")
        lab = analyses_by_poc.get("lab")
        field = analyses_by_poc.get("field")
        if not field and lab:
            return "Results"
        else:
            return poc_title

    def matching_analysis_in_spec(self, analysis, result_range):
        return analysis.getKeyword() == result_range["keyword"]

    def any_matching_analysis_in_spec(self, analysis, spec):
        analysis_match = False
        result_ranges = spec.getResultsRange()
        for result_range in result_ranges:
            if analysis.getKeyword() == result_range["keyword"]:
                analysis_match = True
        return analysis_match

    def get_pages_hydro(self, options):
        if options.get("orientation", "") == "portrait":
            num_per_page = 3
        elif options.get("orientation", "") == "landscape":
            num_per_page = 5
        else:
            logger.error("get_pages: orientation unknown")
            num_per_page = 3
        logger.info(
            "get_pages: col len = {}; num_per_page = {}".format(
                len(self.collection), num_per_page
            )
        )
        pages = []
        new_page = []
        for idx, col in enumerate(self.collection):
            if idx % num_per_page == 0:
                if len(new_page):
                    pages.append(new_page)
                    logger.info("New page len = {}".format(len(new_page)))
                new_page = [col]
                continue
            new_page.append(col)

        if len(new_page) > 0:
            pages.append(new_page)
            logger.info("Last page len = {}".format(len(new_page)))
        return pages

    def get_pages_dynamic(self, options, port_num, land_num):
        if options.get("orientation", "") == "portrait":
            num_per_page = port_num
        elif options.get("orientation", "") == "landscape":
            num_per_page = land_num
        else:
            logger.error("get_pages: orientation unknown")
            num_per_page = port_num
        logger.info(
            "get_pages: col len = {}; num_per_page = {}".format(
                len(self.collection), num_per_page
            )
        )
        pages = []
        new_page = []
        for idx, col in enumerate(self.collection):
            if idx % num_per_page == 0:
                if len(new_page):
                    pages.append(new_page)
                    logger.info("New page len = {}".format(len(new_page)))
                new_page = [col]
                continue
            new_page.append(col)

        if len(new_page) > 0:
            pages.append(new_page)
            logger.info("Last page len = {}".format(len(new_page)))
        return pages

    def get_location_address(self, location):
        address = location.getAddress()[0].get("address")
        city = location.getAddress()[0].get("city")
        country = location.getAddress()[0].get("country")
        if not (address or city or country):
            return
        return "{0}, {1}, {2}".format(address, city, country)

    # ------------------------Hydro end--------------------------------------

    # ------------------------RGN start--------------------------------------

    def get_all_attachments(self, collection):
        attachments = []
        for sample in collection:
            sample_attachments = sample.get_sorted_attachments("r")
            if sample_attachments:
                attachments.extend(sample_attachments)
        return attachments

    # ------------------------RGN end--------------------------------------

    # ------------------------Cannabis start---------------------------------
    def get_date_analysed(self, sample):
        from_date = ""
        to_date = ""
        analyses = self.get_analyses_by(sample)
        all_dates = []
        for analysis in analyses:
            date_captured = analysis.ResultCaptureDate
            if date_captured:
                all_dates.append(date_captured)
        all_dates.sort()
        if len(all_dates) > 0:
            from_date = self.to_localized_date(all_dates[0])
            to_date = self.to_localized_date(all_dates[-1])
        return [from_date, to_date]

    def get_common_row_data_cannabis(self, collection, poc, category):
        """A version of get_common_row_data for Cannabis"""
        model = collection[0]
        analyses = self.get_analyses_by(collection, poc=poc, category=category)
        common_data = []
        for analysis in analyses:
            datum = [
                analysis.Title(),
                "-",
                model.get_formatted_unit(analysis),
                "-",
                False,
                False,
                "",
                "",
            ]
            # verifier = self.get_verifier_by_analysis(analysis)
            datum[4] = self.is_analysis_accredited(analysis)
            datum[5] = self.is_analysis_method_subcontracted(analysis)
            specification = analysis.getSpecification()
            publication_specification = analysis.getPublicationSpecification()
            spec = publication_specification or specification
            if spec:
                for result_range in spec.getResultsRange():
                    if result_range.get("keyword") == analysis.Keyword:
                        min_val = result_range.get("min")
                        max_val = result_range.get("max")
                        datum[6] = "{0} - {1}".format(min_val, max_val)
            if analysis.Method:
                datum[1] = analysis.Method.Title()
            instruments = analysis.getAnalysisService().getInstruments()
            # TODO: Use getInstruments
            instr_list = []
            if instruments:
                for i, instrument in enumerate(instruments):
                    title = instrument.Title()
                    if title in instr_list:
                        continue
                    instr_list.append(title)
                datum[3] = " ".join(instr_list)
            common_data.append(datum)
        unique_data = self.uniquify_items(common_data)
        return unique_data

    # -----------------------Cannabis end------------------------------

    def get_common_row_data_by_poc(self, collection, poc):
        model = collection[0]
        analyses = self.get_analyses_by(collection, poc=poc)
        common_data = []
        if not analyses:
            return
        for analysis in analyses:
            datum = [
                analysis.Title(),
                "-",
                model.get_formatted_unit(analysis),
                "-",
            ]
            if analysis.Method:
                datum[1] = analysis.Method.Title()
            instruments = analysis.getAnalysisService().getInstruments()
            # TODO: Use getInstruments
            instr_list = []
            if instruments:
                for i, instrument in enumerate(instruments):
                    title = instrument.Title()
                    if title in instr_list:
                        continue
                    instr_list.append(title)
                datum[3] = " ".join(instr_list)
            common_data.append(datum)
        unique_data = self.uniquify_items(common_data)
        return unique_data

    def get_analyses_parameters(
        self, collection=None, poc=None, category=None
    ):
        analyses = self.get_analyses_by(collection, poc=poc, category=category)
        analyses_parameters = []
        for c, analysis in enumerate(analyses):
            if analysis.getCategory().Title() == "Preparation":
                continue
            methods = analysis.getAnalysisService().getAvailableMethods()
            for m, method in enumerate(methods):
                title = method.Title()
                description = method.Description()
                method_id = method.getId()
                rec = {
                    "title": title,
                    "description": description,
                    "method_id": method_id,
                }

                if rec in analyses_parameters:
                    continue
                analyses_parameters.append(rec)
        items = sorted(analyses_parameters, key=lambda item: item["method_id"])
        return items

    def get_analyses_instruments(
        self, collection=None, poc=None, category=None
    ):
        analyses = self.get_analyses_by(collection, poc=poc, category=category)
        analyses_parameters = []
        for c, analysis in enumerate(analyses):
            instruments = analysis.getAnalysisService().getInstruments()
            for i, instrument in enumerate(instruments):
                title = instrument.Title()
                description = instrument.Description()
                rec = {"description": "{}. {}".format(title, description)}
                if rec in analyses_parameters:
                    continue
                analyses_parameters.append(rec)
        items = sorted(
            analyses_parameters, key=lambda item: item["description"]
        )
        return items

    def get_analyses_preparations(
        self, collection=None, poc=None, category=None
    ):
        query = {"portal_type": "AnalysisCategory", "title": "Preparation"}
        super_cat = False
        analyses = []
        for brain in api.search(query, SETUP_CATALOG):
            super_cat = SuperModel(brain.UID)

        if not super_cat:
            return []
        analyses = self.get_analyses_by(collection, category=super_cat)

        analyses_parameters = []
        for c, analysis in enumerate(analyses):
            an_service = analysis.getAnalysisService()
            title = an_service.Title()
            description = an_service.Description()
            sort_key = an_service.getSortKey()
            an_parameter = "{}. {}".format(title, description)
            rec = {
                "title": title,
                "sortKey": sort_key,
                "an_parameter": an_parameter,
            }
            if rec in analyses_parameters:
                continue
            analyses_parameters.append(rec)
        items = sorted(
            analyses_parameters, key=lambda item: item["sortKey"], reverse=True
        )
        return items

    def get_batch(self, collection=None):
        if all([getattr(i.Batch, "id", "") for i in collection]):
            return collection[0].Batch.id
        return None

    def is_batch_unique(self, collection=None):
        samples = collection
        # bug doesn't check if i.Batch could None and therefore throws
        # NoneType error
        batches = [i.Batch.id for i in samples if getattr(i.Batch, "id", "")]
        return len(set(batches)) == 1

    def is_batch_unique_2(self, collection=None):
        batches = []
        for sample in collection:
            if sample.Batch:
                if sample.Batch.id not in batches:
                    batches.append(sample.Batch.id)
            else:
                return False
        return len(batches) == 1

    def is_sps_unique(self, collection=None):
        """Checks for unique sample points in a batch"""
        if not self.is_batch_unique(collection):
            return False
        spls = []
        for spl in collection:
            if getattr(spl, "getSamplePointLocation"):
                if spl.getSamplePointLocation():
                    spls.append(spl.getSamplePointLocation().Title())
        if not spls:
            return True

        return len(set(spls)) == 1

    def get_order_number(self, collection=None):
        if all([getattr(i, "ClientOrderNumber", "") for i in collection]):
            return collection[0].ClientOrderNumber
        return None

    def is_analysis_accredited(self, analysis):
        if analysis.Accredited:
            return True
        return False

    def is_analysis_method_savcregistered(self, analysis):
        if analysis.Method:
            if getattr(analysis.Method, "SAVCRegistered", ""):
                return True
        return False

    def is_analysis_method_accreditted(self, analysis):
        if analysis.Method:
            if analysis.Method.Accredited:
                return True
        return False

    def is_out_of_range(self, analysis, spec_type="Specification"):
        return is_out_of_range(analysis.instance, spec_type=spec_type)[0]

    def get_extra_data(self, collection=None, poc=None, category=None):
        analyses = self.get_analyses_by(collection)
        analyses = self.sort_items_by("DateSampled", analyses)
        sampled_from = analyses[0].DateSampled
        to = analyses[-1].DateSampled

        analysis_title = ""
        for an in analyses:
            if an.Method:
                analysis_title = an.Title()
                break
        accredited_symbol = "{}//++resource++bika.coa.images/star.png".format(
            self.portal_url
        )
        subcontracted_method = (
            "{}//++resource++bika.coa.images/outsourced.png".format(
                self.portal_url
            )
        )
        outofrange_symbol = (
            "{}//++resource++bika.coa.images/outofrange.png".format(
                self.portal_url
            )
        )
        datum = {
            "methods": [],
            "from": sampled_from,
            "to": to,
            "analysis_title": analysis_title,
            "accredited_symbol": accredited_symbol,
            "subcontracted_method": subcontracted_method,
            "outofrange_symbol": outofrange_symbol,
        }

        for analysis in analyses:
            methods = analysis.getAnalysisService().getAvailableMethods()
            for method in methods:
                if analysis.Method.Title() == method.Title():
                    continue
                title = method.Title()
                description = method.Description()
                accredited = method.Accredited
                supplier = bool(get_method_supplier(method))
                rec = {
                    "title": title,
                    "description": description,
                    "accredited": accredited,
                    "supplier": supplier,
                }

                if rec in datum["methods"]:
                    continue
                datum["methods"].append(rec)
        return datum

    def get_verifier(self, collection):
        model = collection[0]
        analyses = self.get_analyses_by([model])
        actor = []
        if analyses:
            actor = getTransitionUsers(analyses[0].getObject(), "verify")
        if not actor:
            return {"verifier": "", "email": ""}

        user_name = actor[0] if actor else ""
        user_obj = api.get_user(user_name)
        roles = ploneapi.user.get_roles(username=user_name)
        date_verified = self.to_localized_time(model.getDateVerified())
        contact = api.get_user_contact(user_obj)
        verifier = {"fullname": "", "role": "", "email": "", "verifier": ""}
        if not contact:
            return verifier

        verifier["fullname"] = contact.getFullname()
        verifier["role"] = roles[0]
        verifier["date_verified"] = date_verified
        verifier["email"] = contact.getEmailAddress()

        if contact.getSalutation():
            verifier["verifier"] = "{}. {}".format(
                contact.getSalutation(), contact.getFullname()
            )
        else:
            verifier["verifier"] = "{}".format(contact.getFullname())

        return verifier

    def get_lab_supervisor(self):
        laboratory = self.laboratory
        contact = laboratory.getSupervisor()
        supervisor = {
            "fullname": "",
            "supervisor": "",
            "signature": "",
            "jobtitle": "",
        }
        if not contact:
            return supervisor

        supervisor["fullname"] = contact.getFullname()
        supervisor["jobtitle"] = contact.getJobTitle()
        if contact.getSalutation():
            salutation = contact.getSalutation()
            fullname = contact.getFullname()
            supervisor["supervisor"] = "{}. {}".format(salutation, fullname)
        else:
            supervisor["supervisor"] = "{}".format(contact.getFullname())
        if contact.getSignature():
            supervisor["signature"] = "{}/Signature".format(
                contact.absolute_url()
            )

        return supervisor

    def get_publisher(self):
        publisher = {
            "today": "{}".format(DateTime().strftime("%Y-%m-%d")),
            "email": "",
            "jobtitle": "",
            "publisher_job": "",
        }
        current_user = api.get_current_user()
        user = api.get_user_contact(current_user)
        publisher["user_url"] = ""
        if not user:
            fullname = api.get_user_fullname(current_user.id)
            publisher["publisher"] = fullname
            return publisher

        publisher["email"] = "{}".format(user.getEmailAddress())
        publisher["jobtitle"] = user.getJobTitle()
        if user.getSalutation():
            publisher["publisher"] = "{}. {}".format(
                user.getSalutation(), user.getFullname()
            )
        else:
            publisher["publisher"] = "{}".format(user.getFullname())
        fullname = publisher["publisher"]
        jobtitle = publisher["jobtitle"]
        publisher["publisher_job"] = "{} - {}".format(fullname, jobtitle)
        if user.getSignature():
            publisher["user_url"] = user.absolute_url()
            publisher["signature"] = "{}/Signature".format(
                user.absolute_url()
            )

        return publisher

    def get_publisher_rgn(self):
        """No salutation"""

        publisher = {
            "today": "{}".format(DateTime().strftime("%Y-%m-%d")),
            "email": "",
            "jobtitle": "",
            "publisher_job": "",
        }
        current_user = api.get_current_user()
        user = api.get_user_contact(current_user)
        publisher["user_url"] = ""
        if not user:
            publisher["publisher"] = "{}".format(current_user.id)
            return publisher

        publisher["email"] = "{}".format(user.getEmailAddress())
        publisher["jobtitle"] = user.getJobTitle()
        publisher["publisher"] = "{}".format(user.getFullname())
        fullname = publisher["publisher"]
        jobtitle = publisher["jobtitle"]
        publisher["publisher_job"] = "{} - {}".format(fullname, jobtitle)
        if user.getSignature():
            publisher["user_url"] = user.absolute_url()

        return publisher

    def has_results_intepretation(self, collection):
        has_additional_info = False
        for model in collection:
            if model.get_resultsinterpretation():
                has_additional_info = True
                break
        return has_additional_info

    def has_remarks(self, collection):
        has_additional_info = False
        for model in collection:
            if model.getRemarks():
                has_additional_info = True
                break
        return has_additional_info

    def has_additional_info(self, collection):
        has_additional_info = False
        if self.has_results_intepretation(collection) or self.has_remarks(
            collection
        ):
            has_additional_info = True
        return has_additional_info

    def get_analyst(self, collection):
        model = collection[0]
        analyses = self.get_analyses_by([model])
        actor = getTransitionUsers(analyses[0], "submit")
        user = actor[0] if actor else ""
        user = api.get_user(user)
        return user.fullname

    def get_verifiers(self, collection):
        analyses = self.get_analyses_by(collection)
        verifiers = []
        for analysis in analyses:
            verifier = self.get_verifier_by_analysis(analysis)
            if verifier in verifiers:
                continue
            verifiers.append(verifier)
        return verifiers

    def get_country_name(self, country):
        vocabulary = self.get_countries()
        title = vocabulary.getValue(country)
        return title

    def get_country_titles(self, countries):
        titles = []
        for country in countries:
            title = str(self.get_country_name(country))
            titles.append(title)
        return ", ".join(titles)

    def get_countries(self):
        items = map(
            lambda country: (_(country.alpha_2), _(country.name)),
            geo.get_countries(),
        )
        return DisplayList(items)

    def get_sex_title(self, model):
        title = model.getObject().Sex
        return str(self.get_sexes().getValue(title))

    def get_sexes(self):
        items = map(lambda item: (_(item[0]), _(item[1])), SEXES)
        return DisplayList(items)

    def get_analyses_methods(self, collection=None, poc=None, category=None):
        analyses = self.get_analyses_by(collection, poc=poc, category=category)
        analyses_parameters = []
        for c, analysis in enumerate(analyses):
            methods = analysis.getAnalysisService().getAvailableMethods()
            for m, method in enumerate(methods):
                title = method.Title()
                description = method.Description()
                method_id = method.getId()
                rec = {
                    "title": title,
                    "description": description,
                    "method_id": method_id,
                }

                if rec in analyses_parameters:
                    continue
                analyses_parameters.append(rec)
        items = sorted(analyses_parameters, key=lambda item: item["method_id"])
        return items

    def get_footer_logo(self):
        registry = getUtility(IRegistry)
        portal_url = self.portal_url
        try:
            logo = registry["bika.footer_logo"]
        except (AttributeError, KeyError):
            return self.get_toolbar_logo()
        return portal_url + logo

    def get_batch_sampler(self, batch, user_id):
        return api.get_user_fullname(user_id)

    def get_batch_purpose_of_testing(self, batch):
        purpose = batch.PurposeOfTesting
        return ", ".join([api.get_object(i).Title() for i in purpose])

    def get_analyst_by_analysis(self, analysis):
        analysis = api.get_object(analysis)
        actor = getTransitionUsers(analysis, "submit")
        analyst = {"fullname": "", "email": "", "analyst": ""}
        if not actor:
            return analyst

        user_name = actor[0] if actor else ""
        user_obj = api.get_user(user_name)
        contact = api.get_user_contact(user_obj)
        if not contact:
            return analyst

        analyst["fullname"] = contact.getFullname()
        analyst["email"] = contact.getEmailAddress()
        if contact.getSalutation():
            analyst["analyst"] = "{}. {}".format(
                contact.getSalutation(), contact.getFullname()
            )
        else:
            analyst["analyst"] = "{}".format(contact.getFullname())

        return analyst

    def get_tracking_id(self, tracking_id):
        if not tracking_id:
            return "-"
        return tracking_id[:12]
