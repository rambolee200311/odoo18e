/** @odoo-module **/

import { Component, onWillStart, useEffect, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { deserializeDateTime, serializeDate } from "@web/core/l10n/dates";
import { formatDateTime, formatMonetary } from "@web/views/fields/formatters";
import { standardFieldProps } from "@web/views/fields/standard_field_props";
import { X2ManyField, x2ManyField } from "@web/views/fields/x2many/x2many_field";
import { ListRenderer } from "@web/views/list/list_renderer";

export class StorageChargeWeekSelector extends Component {
    static template = "wd_stock_report.StorageChargeWeekSelector";
    static props = { ...standardFieldProps };

    setup() {
        this.orm = useService("orm");
        this.state = useState({ weeks: [], loading: false });
        this.week_request_id = 0;
        useEffect(
            (date_from, date_to) => {
                this.load_weeks(date_from, date_to);
            },
            () => {
                const { date_from, date_to } = this.props.record.data;
                return [date_from ? serializeDate(date_from) : false, date_to ? serializeDate(date_to) : false];
            }
        );
    }

    async load_weeks(date_from, date_to) {
        const request_id = ++this.week_request_id;
        this.state.weeks = [];
        this.state.loading = Boolean(date_from && date_to);
        if (!date_from || !date_to) {
            if (this.props.record.data[this.props.name]) {
                this.props.record.update({ [this.props.name]: false });
            }
            this.state.loading = false;
            return;
        }
        try {
            const weeks = await this.orm.call("storage.charge.report", "get_available_billing_weeks", [date_from, date_to]);
            if (request_id !== this.week_request_id) {
                return;
            }
            this.state.weeks = weeks;
            const selected_week = this.props.record.data[this.props.name];
            if (selected_week && !weeks.some((week) => week.value === selected_week)) {
                this.props.record.update({ [this.props.name]: false });
            }
        } catch (error) {
            if (request_id === this.week_request_id) {
                console.error("Could not load pallet-week options", error);
            }
        } finally {
            if (request_id === this.week_request_id) {
                this.state.loading = false;
            }
        }
    }

    on_change(event) {
        const selected_week = event.target.value || false;
        const updates = { [this.props.name]: selected_week };
        const { week_from, week_to } = this.props.record.data;
        if (this.props.name === "week_from" && selected_week && week_to && selected_week > week_to) {
            updates.week_to = false;
        } else if (this.props.name === "week_to" && selected_week && week_from && selected_week < week_from) {
            updates.week_from = false;
        }
        this.props.record.update(updates);
    }
}

registry.category("fields").add("storage_charge_week_selector", {
    component: StorageChargeWeekSelector,
    supportedTypes: ["char"],
});

export class StorageChargeReportLineListRenderer extends ListRenderer {
    static template = "wd_stock_report.StorageChargeReportLineListRenderer";
    static rowsTemplate = "wd_stock_report.StorageChargeReportLineListRenderer.Rows";
    static recordRowTemplate = "wd_stock_report.StorageChargeReportLineListRenderer.RecordRow";
    static props = [...ListRenderer.props, "tier_columns?", "tier_quantities?", "tier_totals?"];

    get is_direct_pallet_report() {
        return this.props.list.resModel === "storage.charge.direct.report.line";
    }

    setup() {
        super.setup();
        this.orm = useService("orm");
        this.expanded_details = useState({ report_line_id: false, details: [], loading: false, page: 0, page_count: 0, total: 0 });
    }

    getActiveColumns(list) {
        const columns = super.getActiveColumns(list);
        const tier_columns = (this.props.tier_columns || []).map((tier) => ({ id: `tier_${tier.id}`, name: `tier_${tier.id}`, type: "tier", label: tier.label, quotation_line_id: tier.id, attrs: { width: "90px" } }));
        let tier_index = columns.findIndex((column) => column.name === "excess_pallet_count");
        if (tier_index < 0) {
            tier_index = columns.findIndex((column) => column.name === "pallet_count");
        }
        columns.splice(tier_index < 0 ? columns.length : tier_index + 1, 0, ...tier_columns);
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
            const page_data_by_line = await this.orm.call(this.props.list.resModel, "get_pallet_details_for_expansion", [[record.resId], requested_page]);
            const page_data = page_data_by_line[record.resId];
            if (this.expanded_details.report_line_id === record.resId && this.expanded_details.page === requested_page) {
                this.expanded_details.total = page_data.total;
                this.expanded_details.page_count = page_data.page_count;
                this.expanded_details.details = page_data.details.map((detail) => {
                    return {
                        ...detail,
                        display_name: detail.virtual_pallet_name || detail.package_name || "",
                        inbound_datetime_display: detail.actual_inbound_datetime ? formatDateTime(deserializeDateTime(detail.actual_inbound_datetime)) : detail.virtual_start_date || "",
                        outbound_datetime_display: detail.actual_outbound_datetime ? formatDateTime(deserializeDateTime(detail.actual_outbound_datetime)) : detail.virtual_end_date || "",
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
                const matrix_by_report = await this.orm.call(this.props.record.resModel, "get_tier_matrix_for_billing_lines", [[this.props.record.resId]]);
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
