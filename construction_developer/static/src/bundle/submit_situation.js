import { registry } from "@web/core/registry";
import { freezeOdooData, waitForDataLoaded } from "@spreadsheet/helpers/model";

async function submitSituation(env, action) {
    const { sale_order_id, dashboard_id, project_id, finalize_action_id } = action.params;

    // Load the Progress Report through the dashboard loader service
    const loader = env.services.spreadsheet_dashboard_loader;
    const dashboard = loader.getDashboard(dashboard_id);
    await dashboard.promise;
    const model = dashboard.model;

    // FILTER
    // fetch filters in the dashboard model
    const filters = model.getters.getGlobalFilters();
    //defining if we need to filter on project or SO
    let modelName, recordId;
    if (project_id) {
        modelName = "project.project";
        recordId = project_id;
    } else {
        modelName = "sale.order";
        recordId = sale_order_id;
    }
    const filter = filters.find((f) => f.modelName === modelName);
    if (!filter) {
        throw new Error(`This Progress Report has no ${modelName} filter`);
    }
    // set the filter
    model.dispatch("SET_GLOBAL_FILTER_VALUE", { id: filter.id });
    const result = model.dispatch("SET_GLOBAL_FILTER_VALUE", {
        id: filter.id,
        value: { operator: "in", ids: [recordId] },
    });
    if (!result.isSuccessful) {
        throw new Error(`Cannot apply the filter: ${result.reasons.join(", ")}`);
    }

    // Wait for the data, freeze and export
    await waitForDataLoaded(model);
    const data = await freezeOdooData(model);
    const excelExport = await model.exportXLSX();

    // Hand over to the "finalize" server action
    return env.services.action.doAction(finalize_action_id, {
        additionalContext: {
            active_id: sale_order_id,
            active_model: "sale.order",
            frozen_spreadsheet_data: JSON.stringify(data),
            frozen_excel_files: excelExport.files,
        },
    });
}

registry.category("actions").add("construction_developer.submit_situation", submitSituation, { force: true });
