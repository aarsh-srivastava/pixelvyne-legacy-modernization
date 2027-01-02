-- id: vw-019
-- category: views
-- title: View reading a table that is not uploaded
-- why: missing_rates is in no uploaded file: unresolved reference, the view stops.
-- expect view:legacy.rates_v: stop
-- blocked: view:legacy.rates_v
CREATE OR REPLACE VIEW rates_v AS
  SELECT code, rate FROM missing_rates;
