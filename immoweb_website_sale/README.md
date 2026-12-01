# Properties and Odoo eCommerce

This optional bridge connects the Properties app to native Odoo eCommerce. Installing it installs Website and eCommerce; it also installs automatically when both Properties and eCommerce are present.

## Website catalogue

The website receives a **Properties** navigation entry at `/properties`, pointing to the native shop's Properties category. Property products are automatically categorized by their existing property type. Other manually assigned eCommerce categories are preserved.

Publish a property with its native **Publish on website** toggle in the first product tab. This is independent of **Publish on Immoweb**. Both channels read the same product fields.

The website shows sale/rent status, the asking price or monthly rent, location, usable/land area, room counts, condition, year, cadastral income and energy-certificate information. It reads the native sales description directly. The **Show exact address** switch is respected: street, house number and unit are omitted when it is off. Only the locality remains visible.

Property products use **Enquire about this property** instead of cart checkout. The dedicated form shows the selected property's details and price, and collects contact information, a message and an optional viewing request. Submission uses Odoo's website-form flow to create a CRM opportunity linked to the actual product variant. Cart endpoints also reject property products. Other products retain standard checkout behavior.

The opportunity has a **Property** link and a stat button opening the property product. The website price, request type and enquiry date are captured at submission. Property specifications are maintained on the product form. Customer contact details stay separate from the property address. If the property's agent has an active internal user in the owning company, the opportunity is assigned to that user.

The form posts to Odoo's native `/website/form/crm.lead` route. A model-level `website_form_input_filter` validates the published property and supplies trusted price, company and assignment values; the native controller handles CSRF, CAPTCHA, contact matching, phone formatting and visitor tracking. The detail and enquiry pages share one property-summary template and native product pricing. Layout uses Odoo/Bootstrap classes without custom frontend assets.

## Shared native gallery

The first tab uses Odoo eCommerce's native product media gallery. Images appear on the website and are supplied to Immoweb from that same gallery. Video entries remain website media; the Immoweb payload takes gallery images only.

On installation, existing extra property photos are copied once into the native gallery, with a migration reference preventing duplicates. Legacy records are preserved, while the native gallery becomes the editable source. Existing prepared Immoweb picture URLs remain valid.

## Installation

Commit both `immoweb_connector` and `immoweb_website_sale` to the Odoo.sh repository, then install **Properties eCommerce**. Normal Odoo website publication and product/company access rules apply. The bridge grants visitors read access to the static property-type catalogue only; it does not expose API credentials, request logs or accounting accounts.

Installation and local service startup are deployment steps. Functional and browser testing are left to the user.

## Optional demo data

With Odoo demo data enabled, this add-on supplies twelve sample properties and twenty-seven native gallery photos. Eleven listings are published on the demo website and one remains an incomplete draft. Immoweb publication starts disabled. The sample catalogue covers sales and monthly rentals, multiple property types, a reserved listing and a hidden-address example. Photo sources are documented in `demo/image_sources.json`.
