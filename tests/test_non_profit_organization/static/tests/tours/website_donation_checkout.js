import { registry } from "@web/core/registry";
import * as tourUtils from "@website_sale/js/tours/tour_utils";

const tourRegistry = registry.category("web_tour.tours");

tourRegistry.add("nonprofit_website_donation_checkout", {
    steps: () => [
        ...tourRegistry.get("donation_snippet_use").steps(),
        tourUtils.goToCheckout(),
        ...tourUtils.fillAddressForm({
            name: "Donation Test Donor",
            phone: "+32 12 34 56 78",
            email: "donor@example.com",
            street: "1 Charity Lane",
            city: "Brussels",
            zip: "1000",
        }),
        {
            content: "Add the donor citizen ID on the nonprofit checkout step",
            trigger: "input[name='x_related_citizen_id_number']",
            run: "edit DONOR-WEB-001",
        },
        {
            content: "Continue from the nonprofit checkout step to payment",
            trigger: "a[name='website_sale_main_button']",
            run: "click",
            expectUnloadPage: true,
        },
        {
            content: "Select the Demo payment method",
            trigger: "input[name='o_payment_radio'][data-provider-code='demo']",
            run: "click",
        },
        ...tourUtils.payWithDemo(),
    ],
});
