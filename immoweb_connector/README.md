# Properties — Odoo.sh 20.0

Each listing is a normal **product.product**. Its standard product template provides the form and shared property information. Quotations, sales orders and invoices reference the same product and retain Odoo pricing, taxes, accounts and cost behavior.

## Properties app

The **Properties** app opens the existing product model with a fixed domain for property products and their property categories. Property cards and list columns show the type, transaction, locality, areas and availability. The app does not introduce another property record.

Install the optional `immoweb_website_sale` bridge to use native Website/eCommerce. It adds a Properties website catalogue, shares the native media gallery between website and Immoweb, and renders the existing property fields directly. Property products use enquiry buttons; ordinary products retain checkout. Website publication and Immoweb publication remain separate toggles.

## Product workflow

1. Open **Sales → Products → Products**, or **Settings → Immoweb → Open property products**.
2. Enable **Property listing** next to the normal Sales/Purchase options. **Immoweb** becomes the first tab for that property product.
3. Complete **Publication**, **Property and price**, **Address**, **Property details**, **Listing description**, **Energy certificate**, and **Photos**.
4. Enable **Publish on Immoweb** and save. Missing essential data is shown on the form and prevents opting an incomplete product into publication.
5. The company connection submits committed changes. The product shows its publication status and the Immoweb link once returned. Request history is available from Immoweb Settings.

Use one standard product variant per property. Choose its owning company so one company connection controls its publication. The **Properties** product search filter finds the property catalogue.

## Standard fields

- Product **name** becomes the headline.
- **Sales price** becomes the asking price. For rent it is the monthly rent, using the same native price field.
- Native **sales taxes** supply tax treatment. The connector computes the price excluding included sales taxes. Positive sales-tax amounts mark Belgian purchase listings as subject to VAT. Configure the actual property taxes correctly in Odoo.
- The native **sales description** is the listing description; it is edited in the first tab for properties.
- The native **product image** is the main listing photo. Further photos are ordered in the first tab.
- **Accounts, categories, costs and invoicing settings** remain standard Odoo fields in their normal tabs.

Amounts are converted to whole EUR using Odoo company currency rates when needed. Configure a EUR exchange rate in Accounting if the company's currency differs. Customer-specific pricelists and fiscal positions do not replace the advertised catalogue price.

The built-in catalogue covers ordinary sale and rental property categories. Projects, auctions and life annuities require additional implementation.

## Connection

Install this Python add-on from the Odoo.sh Git repository. Dependencies are standard Sales, CRM, Settings and Automation modules, plus Requests and Pillow.

In **Settings → Immoweb**, select TEST or production and enter the partner API key, registered agency reference and software name. Enter an authorized Immoweb PRO login or a refresh token. Token refresh is automatic; blank token inputs preserve stored tokens. Enable automatic publishing once ready.

Product mapping is built in. Extend `product.product._immoweb_payload()` when adding another Immoweb attribute.

## Updates and withdrawal

Product and template saves, photos, agent, taxes, country and property subtype changes enqueue updates. Each variant has a stable external listing reference. The connector waits for an outstanding request to finish before sending a later revision, and skips identical payloads.

Turning off **Publish on Immoweb**, marking the property **Sold** or **Rented**, archiving or deleting it deactivates its existing listing. Turning off publishing in Settings pauses the company connection and does not withdraw its portfolio.

Odoo owns the listing data. Immoweb responses provide processing status and listing IDs. An accepted request remains processing until PROCESSED. Rejections and uncertain submission outcomes remain visible for an administrator to resolve.

Saves create a native Odoo cron trigger in the same transaction. Odoo wakes the scheduled-action worker after commit; network calls run in that worker, outside the product save. Its time budget, progress reporting and a one-minute fallback manage the queue. Reconciliation reads products and their bindings in batches and also picks up missed relation changes and currency-rate effects. Publication depends on Immoweb processing and Odoo.sh workers; a two-second public-site update is not guaranteed.

## Photos and access

Property photos are prepared as JPEG snapshots with token-protected HTTPS URLs. Publishing pictures requires an externally reachable HTTPS web.base.url. After checking the token, the route uses Odoo's native binary streaming. Identical images are reused per listing, and snapshots are retained for asynchronous retrieval.

Settings and request history are restricted to Settings administrators. Property editing uses normal product permissions. Additional photos follow product-manager and company permissions. Neutralization disables publishing and clears secrets; production API calls are also blocked on Odoo.sh development and staging branches.

Agree an existing-portfolio migration with Immoweb before linking adverts from another software package. New estate references can create separate adverts. Linked connection identities and environments are fixed. This connector never resets the full portfolio.

## Rocket Boost

Ask Immoweb to enable the [Visibility API](https://developer.immoweb.be/resources/classifieds/visibility/1) on the TEST API key, then on production after integration acceptance. It uses the same PRO authentication and the classified UUID returned by Pipeline.

Enable **Allow Rocket Boost purchases** in Immoweb Settings. A Settings administrator can refresh eligibility in the property's first tab, select **Activate Rocket Boost**, review the property and agency, and explicitly confirm activation. Normal property edits never purchase a Boost. Immoweb sets the price and duration; the API does not quote a price.

The existing scheduled worker records each purchase before sending it, refreshes eligibility, and submits activation once. It preserves the purchase reference for billing support. A timeout or interrupted submission blocks another purchase until the outcome is reconciled. **Check with Immoweb** refreshes current and previous boost periods; observing an active Boost resolves the pending activation, but an absent active Boost alone cannot prove that no purchase occurred. Only use **Confirm not purchased** after verifying this with Immoweb. Disabling the connection or Rocket Boost cancels purchases that have not yet been submitted.

**Purchase history**, **Immoweb boost periods** and **Monthly consumption** are available in Immoweb Settings. Boost periods include activations made outside Odoo and are retrieved when refreshing a property's Boost status. Consumption shows used, free, billed and remaining quantities, promotion allowances, the import date and whether the month is estimated or invoiced. Figures include updates through the day before import and cannot guarantee that an activation will be free.

API contract: [official Immoweb developer portal](https://developer.immoweb.be/), Classifieds Pipeline v3.9.23, User Management v1 and Visibility v1.1.0.
