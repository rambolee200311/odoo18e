/** @odoo-module **/

import BarcodePickingModel from "@stock_barcode/models/barcode_picking_model";
import { patch } from "@web/core/utils/patch";

patch(BarcodePickingModel.prototype, {
    splitBarcode(barcode) {
        const barcodes = super.splitBarcode(...arguments);
        if (this.config.pytes_aggregate_serial_skip_enabled && this.selectedLine?.product_id?.tracking === "serial" && barcodes.length > 3) {
            return barcodes.slice(3);
        }
        return barcodes;
    },
});
