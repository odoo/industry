# Optional property demo catalogue

Loaded only when Odoo demo data is enabled. The catalogue contains twelve property products: eleven website listings and one incomplete, unpublished draft. Every product has illustrative photos in the native eCommerce image gallery. All products start with Immoweb publication disabled.

The examples include apartments, a studio, a loft, townhouses, a villa, a cottage, a farmhouse and offices, covering sales, monthly rentals, a reserved property and a hidden-address listing. Descriptions, prices, addresses and specifications are fictional demo information; the photographs illustrate the property types.

The photographs are copied unchanged from the local Odoo `real_estate`, `property_listing` and `coworking` industry demo assets. Original source paths and sample record names are recorded in `image_sources.json`. Installing these photos requires no dependency on those industries.

Records retain stable external IDs and use `noupdate` so later upgrades preserve edits to the demo products. Demo images are ordered after existing user images. The original three products in the local `immoweb_demo20` database are reused through external-ID aliases.
