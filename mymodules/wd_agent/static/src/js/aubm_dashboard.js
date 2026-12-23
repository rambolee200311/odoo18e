/** @odoo-module **/

import { Component, onWillStart, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { _t } from "@web/core/l10n/translation";

// 分析范围与数据权限由服务端校验；组件仅管理筛选状态和展示返回的聚合值。
export class WdAgentAnalyticsDashboard extends Component {
    static template = "wd_agent.WdAgentAnalyticsDashboard";
    static props = ["*"];

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.notification = useService("notification");
        this.state = useState({
            loading: true,
            dashboard: null,
            filters: {
                date_from: "",
                date_to: "",
                user_id: "",
                model_id: "",
                thread_id: "",
                run_id: "",
                task_status: "",
                usage_status: "",
                skill_id: "",
                skill_version_id: "",
                metric: "spend",
                group_by: "day",
            },
        });
        onWillStart(() => this.loadDashboard());
    }

    async loadDashboard() {
        this.state.loading = true;
        try {
            const dashboard = await this.orm.call(
                "wd.agent.analytics.service", "get_dashboard_data", [this.state.filters]
            );
            this.state.dashboard = dashboard;
            this.state.filters = { ...this.state.filters, ...dashboard.filters };
            this.state.filters.user_id = dashboard.filters.user_id || "";
            this.state.filters.thread_id = dashboard.filters.thread_id || "";
            this.state.filters.run_id = dashboard.filters.run_id || "";
            this.state.filters.skill_id = dashboard.filters.skill_id || "";
            this.state.filters.skill_version_id = dashboard.filters.skill_version_id || "";
        } catch (error) {
            this.notification.add(_t("Unable to load Agent Analytics. Check the current user's data access and filters."), { type: "danger" });
        } finally {
            this.state.loading = false;
        }
    }

    onFilterInput(ev) {
        const { name, value } = ev.target;
        if (name === "thread_id") {
            this.state.filters[name] = value ? Number(value) : "";
        } else if (name === "user_id") {
            this.state.filters[name] = value ? Number(value) : "";
        } else {
            this.state.filters[name] = value;
        }
    }

    onSkillChange(ev) {
        const value = ev.target.value;
        const [skillId, versionId] = value ? value.split(":").map(Number) : ["", ""];
        this.state.filters.skill_id = skillId;
        this.state.filters.skill_version_id = versionId;
    }

    isSkillSelected(item) {
        return Number(this.state.filters.skill_id) === item.document_id
            && Number(this.state.filters.skill_version_id) === item.version_id;
    }

    onMetricChange(ev) {
        this.state.filters.metric = ev.target.value;
        if (ev.target.value === "active_users") this.state.filters.group_by = "day";
        this.loadDashboard();
    }

    onGroupChange(ev) {
        this.state.filters.group_by = ev.target.value;
        this.loadDashboard();
    }

    async applyFilters(ev) {
        ev?.preventDefault();
        await this.loadDashboard();
    }

    selectPanel(panel) {
        if (panel === "usage") {
            this.state.filters.metric = "responses";
        } else if (panel === "spend") {
            this.state.filters.metric = "spend";
        }
        this.loadDashboard();
    }

    get activePanel() {
        return this.state.filters.metric === "spend" ? "spend" : "usage";
    }

    displayAmount(value) {
        if (value === false || value === undefined || value === null || value === "") return "—";
        return `${value} USD`;
    }

    displayValue(value) {
        if (value === false || value === undefined || value === null || value === "") return "—";
        return String(value);
    }

    barWidth(group) {
        const value = Number(group.share_percent || 0);
        return Math.max(0, Math.min(100, Number.isFinite(value) ? value : 0));
    }

    isPositiveDecimal(value) {
        if (value === false || value === undefined || value === null) return false;
        const text = String(value).trim();
        if (!/^-?\d+(?:\.\d+)?$/.test(text)) return false;
        const [whole, fraction = ""] = text.replace(/^-/, "").split(".");
        const positive = BigInt(whole + fraction) > 0n;
        return positive && !text.startsWith("-");
    }

    get metricLabel() {
        return {
            spend: _t("Known spend (USD)"),
            responses: _t("Responses"),
            input_tokens: _t("Input tokens"),
            function_calls: _t("Function calls"),
            hosted_ci_sessions: _t("Hosted CI sessions"),
        }[this.state.dashboard?.chart?.metric] || _t("Metric");
    }

    async openNative(viewType) {
        if (viewType === "responses") {
            await this.action.doAction("wd_agent.action_wd_agent_usage_responses");
            return;
        }
        const views = viewType === "pivot"
            ? [[false, "pivot"], [false, "list"]]
            : viewType === "graph"
                ? [[false, "graph"], [false, "list"]]
                : [[false, "list"], [false, "form"]];
        await this.action.doAction({
            type: "ir.actions.act_window",
            name: _t("Agent Usage"),
            res_model: "wd.agent.usage.run",
            views,
            target: "current",
        });
    }

    async openBudgets() {
        await this.action.doAction("wd_agent.action_wd_agent_budgets");
    }

    async openAdjustments() {
        await this.action.doAction("wd_agent.action_wd_agent_budget_adjustments");
    }

    get taskStatusRows() {
        const values = this.state.dashboard?.kpis?.task_status_counts || {};
        return Object.entries(values).map(([status, count]) => ({ status, count }));
    }

    statusLabel(status) {
        return {
            running: _t("Running"),
            completed: _t("Completed"),
            incomplete: _t("Incomplete"),
            failed: _t("Failed"),
            interrupted: _t("Interrupted"),
            unknown: _t("Unknown"),
        }[status] || status;
    }
}

registry.category("actions").add("wd_agent.analytics", WdAgentAnalyticsDashboard);
