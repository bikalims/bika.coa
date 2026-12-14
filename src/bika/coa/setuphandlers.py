 # -*- coding: utf-8 -*-

from Products.CMFCore.utils import getToolByName
from bika.coa import PRODUCT_NAME
from bika.coa import PROFILE_ID
from bika.coa import logger
from plone.dexterity.schema import SCHEMA_CACHE


def pre_install(portal_setup):
    """Runs before the first import step of the *default* profile
    This handler is registered as a *pre_handler* in the generic setup profile
    :param portal_setup: SetupTool
    """
    logger.info("{} pre-install handler [BEGIN]".format(PRODUCT_NAME.upper()))
    context = portal_setup._getImportContext(PROFILE_ID)
    portal = context.getSite()  # noqa

    # # Only install senaite.lims once!
    # qi = portal.portal_quickinstaller
    # if not qi.isProductInstalled("senaite.lims"):
    #     portal_setup.runAllImportStepsFromProfile("profile-senaite.lims:default")

    logger.info("{} pre-install handler [DONE]".format(PRODUCT_NAME.upper()))


def post_install(portal_setup):
    """Runs after the last import step of the *default* profile
    This handler is registered as a *post_handler* in the generic setup profile
    :param portal_setup: SetupTool
    """
    logger.info("{} post-install handler [BEGIN]".format(PRODUCT_NAME.upper()))
    context = portal_setup._getImportContext(PROFILE_ID)
    portal = context.getSite()  # noqa

    # update senaite_setup_catalog
    pc = getToolByName(portal, 'portal_catalog')
    if 'getSupplier' not in pc.indexes():
        logger.info("{} post-install handler: add getSupplier to portal catalog".format(PRODUCT_NAME.upper()))
        pc.addIndex('getSupplier', 'FieldIndex')
        pc.addColumn('getSupplier')
        pc.manage_reindexIndex('getSupplier')
    add_results_report_extras_behavior(portal)
    add_method_supplier_behavior(portal)

    logger.info("{} post-install handler [DONE]".format(PRODUCT_NAME.upper()))


def add_results_report_extras_behavior(portal):
    """Add IExtendedResultsReport behavior to ResultsReport."""
    type_name = 'ResultsReport'
    behavior_name = 'bika.coa.extenders.arreport.IExtendedResultsReport'

    fti = getToolByName(portal, "portal_types")[type_name]
    behaviors = list(fti.behaviors)
    if behavior_name not in behaviors:
        behaviors.append(behavior_name)
        fti.behaviors = tuple(behaviors)
    # Reports may already have cached their interfaces during core migration.
    # Refresh once, even if an earlier step already updated the FTI.
    SCHEMA_CACHE.invalidate(fti)


def add_method_supplier_behavior(portal):
    """Enable Supplier on DX Methods without replacing existing behaviors."""
    fti = getToolByName(portal, "portal_types").get("Method")
    if fti is None or fti.meta_type != "Dexterity FTI":
        return
    behavior_name = "bika.coa.method_supplier"
    if behavior_name not in fti.behaviors:
        fti.behaviors = tuple(fti.behaviors) + (behavior_name,)
