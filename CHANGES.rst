Changelog
=========

2.7.2 (2026-12-15)
------------------

This release supports Ingwe 4.3 and Bika Aquaculture on SENAITE 2.7.
It uses ResultsReport for certificates and no longer requires
``senaite.timeseries``.

- Publish COAs in a single transaction to prevent partial publication.
- Store CSV files through the ResultsReport behaviour. Refresh the
  behaviour cache before restoring legacy CSV files during upgrades.
- Format preview numbers using the ResultsReport ID server settings.
- Use accreditation logo URLs from SENAITE Impress in report templates.
- Read Sample Point registration numbers from Bika Extras or legacy
  SENAITE core fields in Legionella reports.
- Remove the Timeseries integration and RGNMulti template from the
  Bika Aquaculture distribution.


1.0.0 (unreleased)
------------------

- First version of `bika.coa`
