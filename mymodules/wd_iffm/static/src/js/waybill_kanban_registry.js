/** @odoo-module */

import { registry } from '@web/core/registry';
import { kanbanView } from '@web/views/kanban/kanban_view';
import { WaybillKanbanValidator } from './waybill_kanban_validator';
import { WaybillKanbanReturnController } from './waybill_kanban_return_controller';

export const waybillKanbanView = {
    ...kanbanView,
    Controller: WaybillKanbanReturnController,
    Renderer: WaybillKanbanValidator,
};

registry.category('views').add('waybill_kanban_validator', waybillKanbanView);
