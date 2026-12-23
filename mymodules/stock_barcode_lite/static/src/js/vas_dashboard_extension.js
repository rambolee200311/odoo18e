/** @odoo-module **/

import { patch } from "@web/core/utils/patch";
import { VasDashboard } from "@wd_warehouse_value_add/js/vas_dashboard";

patch(VasDashboard.prototype, {
    openPalletizationScan() {
        return this.action.doAction("stock_barcode_lite.action_vas_palletization_scan");
    },
});
