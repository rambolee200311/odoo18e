/** @odoo-module **/

import { patch } from "@web/core/utils/patch";
import { FormController } from "@web/views/form/form_controller";
import { useService } from "@web/core/utils/hooks";

patch(FormController.prototype, {
    setup() {
        super.setup(...arguments);
        this.wdAgentAction = useService("action");
    },

    openWdAgent() {
        const record = this.model.root;
        const context = {
            active_model: this.props.resModel,
            active_id: record.resId || false,
            active_ids: record.resId ? [record.resId] : [],
        };
        return this.wdAgentAction.doAction("wd_agent.action_wd_agent", {
            additionalContext: context,
        });
    },

    get showWdAgentButton() {
        return !["wd.agent.access", "wd.agent.api.registry", "wd.agent.api.method.wizard", "wd.agent.api.analysis.wizard"].includes(this.props.resModel);
    },
});
