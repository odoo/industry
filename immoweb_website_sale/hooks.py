def post_init_hook(env):
    env["ir.model.data"].search([
        ("module", "=", "immoweb_website_sale"), ("model", "=", "product.public.category"),
    ]).write({"noupdate": True})
    products = env["product.template"].with_context(active_test=False).search([("immoweb_is_property", "=", True)])
    products._sync_property_categories()
    for product in products:
        if product.image_1920 and not product.product_template_image_ids:
            product._set_extra_image_from_main_image(product.image_1920, skip_update=True)
        sequence = max(product.product_template_image_ids.mapped("sequence"), default=0) + 10
        for photo in product.immoweb_image_ids:
            if photo.image_1920 and not env["product.image"].search_count([("property_legacy_image_id", "=", photo.id)]):
                env["product.image"].create({
                    "name": photo.name, "sequence": sequence, "image_1920": photo.image_1920,
                    "product_tmpl_id": product.id, "property_legacy_image_id": photo.id,
                })
                sequence += 10
    env["website"].search([])._ensure_property_menu()
    env["immoweb.backend"].search([])._sync_automations()
