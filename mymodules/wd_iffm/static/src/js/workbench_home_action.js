/** @odoo-module **/

import { Component, useState, onWillStart } from "@odoo/owl";
import { View } from "@web/views/view";
import { useWorkbenchReturnState } from "./workbench_return_state";

//切换进口货代首页视图
export class WdIffmWorkbench extends Component {
    static template = "wd_iffm.wd_iffm_workbench_template";
    static components = { View };

    setup() {
        this.viewService = this.env.services.view;

        this.state = useState({
            activeTab: "waybill_near_due",
            activeView: "list",  // 默认显示看板视图
            filters: {
                project_id: "",
                shipping_company_id: "",
                eta_date_from: "",
                eta_date_to: ""
            },
            projectOptions: [],
            shippingCompanyOptions: [],
            dashboardData: {
                waybill: { near_due_count: 0, overdue_count: 0 },
                handover: { near_due_count: 0, overdue_count: 0 },
                clearance: { near_due_count: 0, overdue_count: 0 },
                total: { waybill_all_count: 0, near_due_count: 0, overdue_count: 0 }
            },
            viewProps: null,
            currentResModel: null,
            currentDomain: []
        });

        // 预警卡片使用接口返回的提单 ID；全部提单卡片直接按筛选条件过滤。
        this.cardConfigs = {
            // 临期提单
            waybill_near_due: {
                res_model: "world.depot.waybill",
                laneCode: "waybill",
                alertType: "near",
                domain: [],
                label: "Near Due Waybills"
            },
            // 逾期提单
            waybill_overdue: {
                res_model: "world.depot.waybill",
                laneCode: "waybill",
                alertType: "overdue",
                domain: [],
                label: "Overdue Waybills"
            },
            // 临期换单
            handover_near_due: {
                res_model: "world.depot.waybill",
                laneCode: "handover",
                alertType: "near",
                domain: [],
                label: "Near Due Handover"
            },
            // 逾期换单
            handover_overdue: {
                res_model: "world.depot.waybill",
                laneCode: "handover",
                alertType: "overdue",
                domain: [],
                label: "Overdue Handover"
            },
            // 临期清关
            clearance_near_due: {
                res_model: "world.depot.waybill",
                laneCode: "clearance",
                alertType: "near",
                domain: [],
                label: "Near Due Clearance"
            },
            // 逾期清关
            clearance_overdue: {
                res_model: "world.depot.waybill",
                laneCode: "clearance",
                alertType: "overdue",
                domain: [],
                label: "Overdue Clearance"
            },
            // 全部提单
            waybill_all: {
                res_model: "world.depot.waybill",
                domain: [],
                label: "All Waybills",
                isAllWaybills: true
            }
        };

        this.returnState = useWorkbenchReturnState(this);

        this.dashboardRequestId = 0;
        this.viewRequestId = 0;

        this.onCardClick = this.onCardClick.bind(this);
        this.onViewTypeClick = this.onViewTypeClick.bind(this);
        this.onFilterChange = this.onFilterChange.bind(this);
        this.clearFilters = this.clearFilters.bind(this);
        this.onViewRecordClicked = this.onViewRecordClicked.bind(this);

        onWillStart(async () => {
            await Promise.all([
                this.loadFilterOptions(),
                this.loadDashboardData(),
            ]);
            await this.loadView(this.state.activeTab);
        });
    }

    async onViewRecordClicked(record) {
//        console.log(1211)
        const actionService = this.env.services.action;
        await actionService.doAction({
            type: "ir.actions.act_window",
            name: "Waybill Details",
            res_model: this.state.currentResModel,
            res_id: record.resId,
            view_mode: "form",
            views: [[false, "form"]],
            target: "current",
        });
    }

    async onFilterChange(field, value) {
        this.state.filters[field] = value;
        await this.applyFilters();
    }

    async clearFilters() {
        this.state.filters = {
            project_id: "",
            shipping_company_id: "",
            eta_date_from: "",
            eta_date_to: ""
        };
        await this.applyFilters();
    }

    async applyFilters() {
        await Promise.all([
            this.loadDashboardData(),
            this.loadView(this.state.activeTab),
        ]);
    }

    getFiltersForRpc() {
        const { project_id, shipping_company_id, eta_date_from, eta_date_to } = this.state.filters;
        return {
            project_id: project_id ? Number(project_id) : false,
            shipping_company_id: shipping_company_id ? Number(shipping_company_id) : false,
            eta_date_from: eta_date_from || false,
            eta_date_to: eta_date_to || false,
        };
    }

    getWaybillFilterDomain(filters = this.getFiltersForRpc()) {
        const domain = [];
        if (filters.project_id) {
            domain.push(["project", "=", filters.project_id]);
        }
        if (filters.shipping_company_id) {
            domain.push(["shipping", "=", filters.shipping_company_id]);
        }
        if (filters.eta_date_from) {
            domain.push(["eta", ">=", filters.eta_date_from]);
        }
        if (filters.eta_date_to) {
            domain.push(["eta", "<=", filters.eta_date_to]);
        }
        return domain;
    }

    async loadFilterOptions() {
        const orm = this.env.services.orm;
        try {
            const result = await orm.call(
                "operation.workbench.dashboard.data",
                "get_filter_options",
                []
            );
            this.state.projectOptions = result?.project_options || [];
            this.state.shippingCompanyOptions = result?.shipping_company_options || [];
        } catch (error) {
            console.error("加载工作台筛选选项失败:", error);
            this.state.projectOptions = [];
            this.state.shippingCompanyOptions = [];
        }
    }

    async loadDashboardData() {
        const orm = this.env.services.orm;
        const requestId = ++this.dashboardRequestId;
        try {
            const data = await orm.call(
                "operation.workbench.dashboard.data",
                "get_dashboard_counts",
                [this.getFiltersForRpc()]
            );
            if (requestId === this.dashboardRequestId) {
                this.state.dashboardData = data;
            }
        } catch (err) {
//            console.error("加载仪表盘数据失败:", error);
            const msg =
                err?.data?.arguments?.[0] ||
                (err?.data?.message ? err.data.message.replace(/^odoo\.exceptions\.[^:]+:\s*/, "") : "") ||
                err?.message ||
                "Unknown Error";

//            this.notification.add(`操作失败：${msg}`, {
//                type: "danger",
//                title: "错误",
//            });
//            console.error("加载仪表盘数据失败:", msg);

            if (requestId === this.dashboardRequestId) {
                this.state.dashboardData = {
                    waybill: { near_due_count: 0, overdue_count: 0 },
                    handover: { near_due_count: 0, overdue_count: 0 },
                    clearance: { near_due_count: 0, overdue_count: 0 },
                    total: { waybill_all_count: 0, near_due_count: 0, overdue_count: 0 }
                };
            }
        }
    }

    async loadLaneRecordIds(laneCode, alertType, filters) {
        const orm = this.env.services.orm;
        try {
            const data = await orm.call(
                "operation.workbench.dashboard.data",
                "get_lane_record_ids",
                [laneCode, alertType, filters]
            );
            return data?.ids || [];
        } catch (error) {
            console.error(`加载${laneCode} ${alertType}记录ID失败:`, error);
            return [];
        }
    }

    async onCardClick(lane, type) {
        const tabId = `${lane}_${type}`;
        if (this.state.activeTab === tabId) {
            return;
        }
        this.state.activeTab = tabId;
        await this.loadView(tabId);
    }

    async onViewTypeClick(viewType) {
        if (this.state.activeView === viewType) {
            return;
        }
        this.state.activeView = viewType;
        await this.loadView(this.state.activeTab);
    }

    async loadView(tabId) {
        const config = this.cardConfigs[tabId];
        if (!config) {
            console.error(`未找到 Tab ID: ${tabId} 的配置`);
            return;
        }

        const requestId = ++this.viewRequestId;
        const filters = this.getFiltersForRpc();
        this.state.viewProps = null;
        this.state.currentResModel = config.res_model;

        try {
            let domain = [];

            if (config.isAllWaybills) {
                domain = this.getWaybillFilterDomain(filters);
            } else {
                const recordIds = await this.loadLaneRecordIds(
                    config.laneCode,
                    config.alertType,
                    filters
                );
                if (requestId !== this.viewRequestId) {
                    return;
                }
                // 空结果必须保留空 ID 域，避免误显示全部记录。
                domain = [["id", "in", recordIds]];
            }

            this.state.currentDomain = domain;

            // 加载视图信息
            const viewInfo = await this.viewService.loadViews({
                resModel: config.res_model,
                views: [[false, this.state.activeView]],
            });
            if (requestId !== this.viewRequestId) {
                return;
            }

            let finalViewType = this.state.activeView;

            // 如果指定视图不存在，尝试其他视图
            if (!viewInfo.views[this.state.activeView]) {
                if (viewInfo.views.kanban) {
                    finalViewType = "kanban";
                    this.state.activeView = "kanban";
                } else if (viewInfo.views.list) {
                    finalViewType = "list";
                    this.state.activeView = "list";
                }
            }

//            this.state.viewProps = {
//                resModel: config.res_model,
//                type: finalViewType,
//                display: {},
//                context: {
//                    search_view_id: viewInfo.views[finalViewType]?.searchViewId,
//                    search_default_state_not_cancel: 1,
//                    search_default_group_by_state: 1
//                },
//                domain: domain,
//                selectRecord: (resId) => {
//                    this.onViewRecordClicked({ resId });
//                },
//                searchViewId: viewInfo.views[finalViewType]?.searchViewId,
////                action: {
////                    id: false,
////                    name: config.label || "Waybill List",
////                    res_model: config.res_model,
////                    type: "ir.actions.act_window",
////                    view_mode: `${finalViewType},form`,
////                    views: [
////                        [viewInfo.views[finalViewType]?.id || false, finalViewType],
////                        [false, "form"],
////                    ],
////                },
//            };

            this.state.viewProps = {
                resModel: config.res_model,
                type: finalViewType,
                display: {},
                context: {
                    search_default_state_not_cancel: 1,
                    search_default_group_by_state: 1
                },
                domain: domain,
                selectRecord: (resId) => {
                    this.onViewRecordClicked({ resId });
                },
                searchViewId: viewInfo.views[finalViewType]?.searchViewId || false,  // 硬编码搜索视图 ID
                ...this.returnState.getEmbeddedViewProps(tabId, finalViewType),
            };
//            console.log("viewProps after load:", JSON.stringify(this.state.viewProps, null, 2));

        } catch (error) {
            if (requestId !== this.viewRequestId) {
                return;
            }
            console.error("Failed to load view:", error);
            this.state.viewProps = null;
        }
    }

    getCurrentTab() {
        const config = this.cardConfigs[this.state.activeTab];
        return {
            label: config ? config.label : this.state.activeTab,
            type: this.state.activeTab.includes("near_due") ? "Near Due" :
                  this.state.activeTab.includes("overdue") ? "Overdue" : "All"
        };
    }
}
