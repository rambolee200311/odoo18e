/** @odoo-module **/

import { onWillStart, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { deserializeDateTime } from "@web/core/l10n/dates";
import { formatDateTime, formatMonetary } from "@web/views/fields/formatters";
import { X2ManyField, x2ManyField } from "@web/views/fields/x2many/x2many_field";
import { ListRenderer } from "@web/views/list/list_renderer";

export class StorageChargeReportLineListRenderer extends ListRenderer {
    static template = "wd_stock_report.StorageChargeReportLineListRenderer";
    static rowsTemplate = "wd_stock_report.StorageChargeReportLineListRenderer.Rows";
    static recordRowTemplate = "wd_stock_report.StorageChargeReportLineListRenderer.RecordRow";
    static props = [...ListRenderer.props, "tier_columns?", "tier_quantities?", "tier_totals?"];

    setup() {
        super.setup();
        this.orm = useService("orm");
        this.expanded_details = useState({ report_line_id: false, details: [], loading: false, page: 0, page_count: 0, total: 0 });
    }

    getActiveColumns(list) {
        const columns = super.getActiveColumns(list);
        const tier_columns = (this.props.tier_columns || []).map((tier) => ({ id: `tier_${tier.id}`, name: `tier_${tier.id}`, type: "tier", label: tier.label, quotation_line_id: tier.id, attrs: { width: "90px" } }));
        const excess_index = columns.findIndex((column) => column.name === "excess_pallet_count");
        columns.splice(excess_index < 0 ? columns.length : excess_index + 1, 0, ...tier_columns);
        return columns;
    }

    get aggregates() {
        const aggregates = super.aggregates;
        for (const tier of this.props.tier_columns || []) {
            aggregates[`tier_${tier.id}`] = { value: (this.props.tier_totals || {})[tier.id] || 0, help: false };
        }
        return aggregates;
    }

    get_tier_quantity(record, tier_id) {
        const line_quantities = (this.props.tier_quantities || {})[record.resId] || {};
        return line_quantities[tier_id] || 0;
    }

    async toggle_details(record, page = null) {
        if (page === null && this.expanded_details.report_line_id === record.resId) {
            this.expanded_details.report_line_id = false;
            this.expanded_details.details = [];
            this.expanded_details.page = 0;
            this.expanded_details.page_count = 0;
            this.expanded_details.total = 0;
            this.expanded_details.loading = false;
            return;
        }
        const requested_page = page === null ? 0 : page;
        if (this.expanded_details.report_line_id !== record.resId) {
            this.expanded_details.page_count = 0;
            this.expanded_details.total = 0;
        }
        this.expanded_details.report_line_id = record.resId;
        this.expanded_details.page = requested_page;
        this.expanded_details.details = [];
        this.expanded_details.loading = true;
        try {
            const page_data_by_line = await this.orm.call("storage.charge.report.line", "get_pallet_details_for_expansion", [[record.resId], requested_page]);
            const page_data = page_data_by_line[record.resId];
            if (this.expanded_details.report_line_id === record.resId && this.expanded_details.page === requested_page) {
                this.expanded_details.total = page_data.total;
                this.expanded_details.page_count = page_data.page_count;
                this.expanded_details.details = page_data.details.map((detail) => {
                    return {
                        ...detail,
                        inbound_datetime_display: detail.actual_inbound_datetime ? formatDateTime(deserializeDateTime(detail.actual_inbound_datetime)) : "",
                        outbound_datetime_display: detail.actual_outbound_datetime ? formatDateTime(deserializeDateTime(detail.actual_outbound_datetime)) : "",
                        unit_price_display: formatMonetary(detail.unit_price, { currencyId: detail.currency_id }),
                        amount_display: formatMonetary(detail.amount, { currencyId: detail.currency_id }),
                    };
                });
            }
        } finally {
            if (this.expanded_details.report_line_id === record.resId && this.expanded_details.page === requested_page) {
                this.expanded_details.loading = false;
            }
        }
    }

    async onCellClicked(record, _column, ev) {
        if (ev.target.special_click) {
            return;
        }
        await this.toggle_details(record);
    }
}

export class StorageChargeReportLinesField extends X2ManyField {
    static components = { ...X2ManyField.components, ListRenderer: StorageChargeReportLineListRenderer };

    setup() {
        super.setup();
        this.orm = useService("orm");
        this.tier_matrix = useState({ columns: [], quantities: {}, totals: {} });
        onWillStart(async () => {
            if (!this.props.record.resId) {
                return;
            }
            try {
                const matrix_by_report = await this.orm.call("storage.charge.report", "get_tier_matrix_for_billing_lines", [[this.props.record.resId]]);
                const matrix = matrix_by_report[this.props.record.resId] || {};
                this.tier_matrix.columns = matrix.columns || [];
                this.tier_matrix.quantities = matrix.quantities || {};
                this.tier_matrix.totals = matrix.totals || {};
            } catch (error) {
                console.error("Could not load storage charge tier columns", error);
            }
        });
    }

    get rendererProps() {
        const props = super.rendererProps;
        props.tier_columns = this.tier_matrix.columns;
        props.tier_quantities = this.tier_matrix.quantities;
        props.tier_totals = this.tier_matrix.totals;
        return props;
    }
}

export const storage_charge_report_lines_field = {
    ...x2ManyField,
    component: StorageChargeReportLinesField,
    additionalClasses: ["o_field_one2many"],
};

registry.category("fields").add("storage_charge_report_lines", storage_charge_report_lines_field);
