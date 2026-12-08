/** @odoo-module **/

import { _t } from "@web/core/l10n/translation";
import { ConfirmationDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { loadCSS, loadJS } from "@web/core/assets";
import { registry } from "@web/core/registry";
import { user } from "@web/core/user";
import { useService } from "@web/core/utils/hooks";
import { session } from "@web/session";
import { standardActionServiceProps } from "@web/webclient/actions/action_plugin";
import { standardFieldProps } from "@web/views/fields/standard_field_props";

import { Component, onMounted, onWillStart, onWillUnmount, proxy, signal, useProps } from "@odoo/owl";

// Leaflet ships with the Map View (web_map); load it on demand like the map view does.
async function loadLeaflet() {
    await Promise.all([
        loadJS("/web_map/static/lib/leaflet/leaflet.js"),
        loadCSS("/web_map/static/lib/leaflet/leaflet.css"),
    ]);
}

// Satellite imagery when a Mapbox token is set in Settings, OpenStreetMap otherwise.
function addBaseLayer(map) {
    const token = session.map_box_token;
    if (token) {
        window.L.tileLayer(
            "https://api.mapbox.com/styles/v1/{id}/tiles/{z}/{x}/{y}?access_token={accessToken}",
            {
                id: "mapbox/satellite-streets-v12",
                accessToken: token,
                tileSize: 512,
                zoomOffset: -1,
                maxZoom: 22,
                maxNativeZoom: 20,
                attribution: '© <a href="https://www.mapbox.com/about/maps/">Mapbox</a> © <a href="http://www.openstreetmap.org/copyright">OpenStreetMap</a>',
            }
        ).addTo(map);
    } else {
        window.L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
            maxZoom: 22,
            maxNativeZoom: 19,
            attribution: '© <a href="http://www.openstreetmap.org/copyright">OpenStreetMap</a>',
        }).addTo(map);
    }
}

// --- Geometry: a local plane in metres around an origin, good enough at farm scale.
const M_PER_DEG_LAT = 110540;
function metresPerDegLng(lat) {
    return 111320 * Math.cos((lat * Math.PI) / 180);
}
function toXY([lng, lat], origin) {
    return [(lng - origin[0]) * metresPerDegLng(origin[1]), (lat - origin[1]) * M_PER_DEG_LAT];
}
function toLngLat([x, y], origin) {
    return [origin[0] + x / metresPerDegLng(origin[1]), origin[1] + y / M_PER_DEG_LAT];
}

export function parseOutline(value) {
    if (!value) {
        return null;
    }
    try {
        const geo = JSON.parse(value);
        return geo && geo.type === "Polygon" && geo.coordinates?.[0]?.length >= 4 ? geo : null;
    } catch {
        return null;
    }
}

function outlineToLatLngs(geo) {
    return geo.coordinates[0].slice(0, -1).map(([lng, lat]) => [lat, lng]);
}

function latLngsToOutline(latLngs) {
    const ring = latLngs.map((p) => [p.lng, p.lat]);
    ring.push(ring[0]);
    return JSON.stringify({ type: "Polygon", coordinates: [ring] });
}

/**
 * Lay beds out inside a garden outline: beds run along the garden's longest edge,
 * side by side, `bedWidth` wide and separated by `pathWidth`.
 */
export function layOutBeds(gardenGeo, bedWidth, pathWidth) {
    const ring = gardenGeo.coordinates[0].slice(0, -1);
    const origin = ring[0];
    const pts = ring.map((p) => toXY(p, origin));
    let best = null;
    for (let i = 0; i < pts.length; i++) {
        const [a, b] = [pts[i], pts[(i + 1) % pts.length]];
        const len = Math.hypot(b[0] - a[0], b[1] - a[1]);
        if (!best || len > best.len) {
            best = { len, ux: (b[0] - a[0]) / len, uy: (b[1] - a[1]) / len };
        }
    }
    const u = [best.ux, best.uy];
    const v = [-best.uy, best.ux];
    const along = pts.map((p) => p[0] * u[0] + p[1] * u[1]);
    const across = pts.map((p) => p[0] * v[0] + p[1] * v[1]);
    const [uMin, uMax] = [Math.min(...along), Math.max(...along)];
    const [vMin, vMax] = [Math.min(...across), Math.max(...across)];
    const count = Math.floor((vMax - vMin + pathWidth) / (bedWidth + pathWidth));
    const point = (a, c) => toLngLat([a * u[0] + c * v[0], a * u[1] + c * v[1]], origin);
    const beds = [];
    for (let i = 0; i < count; i++) {
        const v0 = vMin + i * (bedWidth + pathWidth);
        const corners = [point(uMin, v0), point(uMax, v0), point(uMax, v0 + bedWidth), point(uMin, v0 + bedWidth)];
        corners.push(corners[0]);
        beds.push(JSON.stringify({ type: "Polygon", coordinates: [corners] }));
    }
    return { beds, length: Math.round((uMax - uMin) * 10) / 10, width: Math.round((vMax - vMin) * 10) / 10 };
}

async function companyCenter(orm) {
    const [company] = await orm.read("res.company", [user.activeCompany.id], ["partner_id"]);
    if (!company?.partner_id) {
        return null;
    }
    const [partner] = await orm.read("res.partner", [company.partner_id.id ?? company.partner_id[0]], [
        "partner_latitude",
        "partner_longitude",
    ]);
    return partner?.partner_latitude && partner?.partner_longitude
        ? [partner.partner_latitude, partner.partner_longitude]
        : null;
}

const PALETTE = ["#E4572E", "#4CB944", "#F3A712", "#2E86AB", "#A23B72", "#3B1F2B", "#F18F01", "#6A994E", "#8E7DBE", "#C73E1D"];

// ---------------------------------------------------------------------------
// Field widget: draw a garden or bed outline on the map
// ---------------------------------------------------------------------------
export class FarmGeoDrawField extends Component {
    static template = "farm.FarmGeoDrawField";
    props = useProps({ ...standardFieldProps });
    mapRef = signal.ref();

    setup() {
        this.orm = useService("orm");
        this.notification = useService("notification");
        this.dialog = useService("dialog");
        this.state = proxy({ drawing: false, points: 0, busy: false });
        this.draft = [];
        onWillStart(loadLeaflet);
        onMounted(() => this.mountMap());
        onWillUnmount(() => this.map?.remove());
    }

    get record() {
        return this.props.record;
    }
    get outline() {
        return parseOutline(this.record.data[this.props.name]);
    }
    get isGarden() {
        return this.record.data.x_farm_type === "garden";
    }

    async mountMap() {
        const L = window.L;
        this.map = L.map(this.mapRef(), { doubleClickZoom: false, scrollWheelZoom: false, maxZoom: 22 });
        addBaseLayer(this.map);
        this.contextLayer = L.layerGroup().addTo(this.map);
        this.shapeLayer = L.layerGroup().addTo(this.map);
        this.map.on("click", (ev) => this.onMapClick(ev));
        this.map.on("dblclick", () => this.finishDrawing());
        await this.drawContext();
        this.drawShape();
        this.map.invalidateSize();
        this.fit();
        setTimeout(() => {
            this.map.invalidateSize();
            this.fit();
        }, 300);
        document.addEventListener("keydown", (this.onKeydown = (ev) => this.keydown(ev)));
        this.map.on("unload", () => document.removeEventListener("keydown", this.onKeydown));
    }

    async drawContext() {
        const domain = [["x_geo_outline", "!=", false]];
        if (this.record.resId) {
            domain.push(["id", "!=", this.record.resId]);
        }
        const others = await this.orm.searchRead("stock.location", domain, ["name", "x_geo_outline", "x_farm_type"]);
        this.contextBounds = null;
        for (const loc of others) {
            const geo = parseOutline(loc.x_geo_outline);
            if (!geo) {
                continue;
            }
            const poly = window.L.polygon(outlineToLatLngs(geo), {
                color: loc.x_farm_type === "garden" ? "#ffffff" : "#d9d9d9",
                weight: loc.x_farm_type === "garden" ? 2 : 1,
                dashArray: "4 4",
                fillOpacity: 0.05,
                interactive: false,
            }).addTo(this.contextLayer);
            this.contextBounds = this.contextBounds ? this.contextBounds.extend(poly.getBounds()) : poly.getBounds();
        }
        this.companyLatLng = await companyCenter(this.orm);
    }

    drawShape() {
        this.shapeLayer.clearLayers();
        const geo = this.outline;
        if (geo) {
            window.L.polygon(outlineToLatLngs(geo), { color: "#ffcc00", weight: 3, fillOpacity: 0.25 }).addTo(this.shapeLayer);
        }
    }

    fit() {
        const geo = this.outline;
        if (geo) {
            this.map.fitBounds(window.L.polygon(outlineToLatLngs(geo)).getBounds(), { padding: [30, 30], maxZoom: 21 });
        } else if (this.contextBounds) {
            this.map.fitBounds(this.contextBounds, { padding: [30, 30], maxZoom: 20 });
        } else if (this.companyLatLng) {
            this.map.setView(this.companyLatLng, 18);
        } else {
            this.map.setView([20, 0], 2);
        }
    }

    // --- drawing
    startDrawing() {
        this.draft = [];
        this.state.drawing = true;
        this.state.points = 0;
        this.shapeLayer.clearLayers();
        this.map.getContainer().style.cursor = "crosshair";
    }

    onMapClick(ev) {
        if (!this.state.drawing) {
            return;
        }
        if (this.draft.length >= 3 && this.map.latLngToContainerPoint(this.draft[0]).distanceTo(ev.containerPoint) < 12) {
            this.finishDrawing();
            return;
        }
        this.draft.push(ev.latlng);
        this.state.points = this.draft.length;
        this.renderDraft();
    }

    renderDraft() {
        const L = window.L;
        this.shapeLayer.clearLayers();
        if (this.draft.length > 1) {
            L.polyline(this.draft, { color: "#ffcc00", weight: 2, dashArray: "6 4" }).addTo(this.shapeLayer);
        }
        for (const [i, p] of this.draft.entries()) {
            L.circleMarker(p, { radius: i ? 4 : 7, color: "#ffcc00", fillOpacity: 1 }).addTo(this.shapeLayer);
        }
    }

    keydown(ev) {
        if (!this.state.drawing) {
            return;
        }
        if (ev.key === "Escape") {
            this.cancelDrawing();
        } else if (ev.key === "Backspace") {
            ev.preventDefault();
            this.draft.pop();
            this.state.points = this.draft.length;
            this.renderDraft();
        } else if (ev.key === "Enter") {
            this.finishDrawing();
        }
    }

    cancelDrawing() {
        this.state.drawing = false;
        this.map.getContainer().style.cursor = "";
        this.drawShape();
    }

    async finishDrawing() {
        if (!this.state.drawing) {
            return;
        }
        if (this.draft.length < 3) {
            this.notification.add(_t("Click at least three corners."), { type: "warning" });
            return;
        }
        this.state.drawing = false;
        this.map.getContainer().style.cursor = "";
        await this.record.update({ [this.props.name]: latLngsToOutline(this.draft) });
        this.drawShape();
    }

    async clearOutline() {
        await this.record.update({ [this.props.name]: false });
        this.drawShape();
    }

    // --- beds
    async layOutBeds() {
        const geo = this.outline;
        const bedWidth = this.record.data.x_bed_width;
        const pathWidth = this.record.data.x_path_width || 0;
        if (!geo || !bedWidth) {
            this.notification.add(_t("Draw the garden and set the bed width first."), { type: "warning" });
            return;
        }
        const layout = layOutBeds(geo, bedWidth, pathWidth);
        if (!layout.beds.length) {
            this.notification.add(_t("The garden is narrower than one bed."), { type: "warning" });
            return;
        }
        const confirmed = await new Promise((resolve) => {
            this.dialog.add(
                ConfirmationDialog,
                {
                    title: _t("Lay out beds"),
                    body: _t(
                        "The outline measures %(length)s m by %(width)s m. It holds %(count)s beds of %(length)s m by %(bed)s m with %(path)s m paths. Existing beds of this garden are moved, missing ones are created.",
                        {
                            length: layout.length,
                            width: layout.width,
                            count: layout.beds.length,
                            bed: bedWidth,
                            path: pathWidth,
                        }
                    ),
                    confirmLabel: _t("Lay out %s beds", layout.beds.length),
                    confirm: () => resolve(true),
                    cancel: () => resolve(false),
                },
                { onClose: () => resolve(false) }
            );
        });
        if (!confirmed) {
            return;
        }
        this.state.busy = true;
        try {
            if (!(await this.record.save())) {
                return;
            }
            const gardenId = this.record.resId;
            const existing = await this.orm.searchRead(
                "stock.location",
                [["location_id", "=", gardenId], ["x_farm_type", "=", "bed"]],
                ["id"],
                { order: "id" }
            );
            const toCreate = [];
            for (const [i, outline] of layout.beds.entries()) {
                const vals = { x_geo_outline: outline, x_bed_length: layout.length, x_bed_width: bedWidth };
                if (existing[i]) {
                    await this.orm.write("stock.location", [existing[i].id], vals);
                } else {
                    toCreate.push({
                        ...vals,
                        name: _t("Bed %s", i + 1),
                        location_id: gardenId,
                        usage: "internal",
                        x_farm_type: "bed",
                    });
                }
            }
            if (toCreate.length) {
                await this.orm.create("stock.location", toCreate);
            }
            await this.record.update({ x_bed_length: layout.length });
            await this.record.save();
            let message = _t("%(count)s beds of %(length)s m laid out.", { count: layout.beds.length, length: layout.length });
            if (existing.length > layout.beds.length) {
                message += " " + _t("%s existing beds no longer fit and were left unchanged.", existing.length - layout.beds.length);
            }
            this.notification.add(message, { type: "success" });
            await this.drawContext();
        } finally {
            this.state.busy = false;
        }
    }
}

registry.category("fields").add("farm_geo_draw", {
    component: FarmGeoDrawField,
    displayName: _t("Farm Outline"),
    supportedTypes: ["text"],
    fieldDependencies: [
        { name: "x_farm_type", type: "selection" },
        { name: "x_bed_width", type: "float" },
        { name: "x_bed_length", type: "float" },
        { name: "x_path_width", type: "float" },
    ],
});

// ---------------------------------------------------------------------------
// Client action: the whole farm, beds coloured by the crop in the ground on a date
// ---------------------------------------------------------------------------
export class FarmMapAction extends Component {
    static template = "farm.FarmMapAction";
    props = useProps({ ...standardActionServiceProps });
    mapRef = signal.ref();

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        const today = new Date();
        this.state = proxy({
            date: today.toISOString().slice(0, 10),
            legend: [],
            counts: { beds: 0, used: 0 },
            empty: false,
        });
        onWillStart(loadLeaflet);
        onMounted(() => this.mountMap());
        onWillUnmount(() => this.map?.remove());
    }

    async mountMap() {
        this.map = window.L.map(this.mapRef(), { maxZoom: 22 });
        addBaseLayer(this.map);
        this.layer = window.L.layerGroup().addTo(this.map);
        this.map.invalidateSize();
        await this.refresh(true);
    }

    async onDateChange(ev) {
        this.state.date = ev.target.value;
        await this.refresh(false);
    }

    async refresh(fit) {
        const L = window.L;
        const locations = await this.orm.searchRead(
            "stock.location",
            [["x_geo_outline", "!=", false], ["x_farm_type", "in", ["garden", "bed"]]],
            ["name", "complete_name", "x_farm_type", "x_geo_outline", "x_bed_workcenter_id", "x_bed_length"]
        );
        const day = `${this.state.date} 12:00:00`;
        const bookings = await this.orm.searchRead(
            "mrp.workorder",
            [["x_is_in_ground", "=", true], ["state", "!=", "cancel"], ["date_start", "<=", day], ["date_finished", ">=", day]],
            ["workcenter_id", "production_id", "product_id", "date_start", "date_finished"]
        );
        const byBed = new Map();
        const colors = new Map();
        for (const b of bookings) {
            const wcId = b.workcenter_id.id ?? b.workcenter_id[0];
            byBed.set(wcId, b);
            const productId = b.product_id.id ?? b.product_id[0];
            if (!colors.has(productId)) {
                colors.set(productId, {
                    color: PALETTE[colors.size % PALETTE.length],
                    name: b.product_id.display_name ?? b.product_id[1],
                });
            }
        }
        this.layer.clearLayers();
        let bounds = null;
        let beds = 0;
        let used = 0;
        for (const loc of locations) {
            const geo = parseOutline(loc.x_geo_outline);
            if (!geo) {
                continue;
            }
            const latLngs = outlineToLatLngs(geo);
            if (loc.x_farm_type === "garden") {
                const poly = L.polygon(latLngs, { color: "#ffffff", weight: 2, fillOpacity: 0.05, dashArray: "6 4" })
                    .bindTooltip(loc.name, { permanent: true, direction: "center", className: "o_farm_map_garden_label" })
                    .addTo(this.layer);
                poly.on("click", () => this.openRecord("stock.location", loc.id));
                bounds = bounds ? bounds.extend(poly.getBounds()) : poly.getBounds();
                continue;
            }
            beds++;
            const wcId = loc.x_bed_workcenter_id && (loc.x_bed_workcenter_id.id ?? loc.x_bed_workcenter_id[0]);
            const booking = wcId && byBed.get(wcId);
            const productId = booking && (booking.product_id.id ?? booking.product_id[0]);
            const style = booking
                ? { color: "#222222", weight: 1, fillColor: colors.get(productId).color, fillOpacity: 0.75 }
                : { color: "#ffffff", weight: 1, fillColor: "#cccccc", fillOpacity: 0.35 };
            if (booking) {
                used++;
            }
            const label = booking
                ? `${loc.name}: ${booking.product_id.display_name ?? booking.product_id[1]}`
                : _t("%s: free", loc.name);
            const poly = L.polygon(latLngs, style).bindTooltip(label).addTo(this.layer);
            poly.on("click", () =>
                booking
                    ? this.openRecord("mrp.production", booking.production_id.id ?? booking.production_id[0])
                    : this.openRecord("stock.location", loc.id)
            );
            bounds = bounds ? bounds.extend(poly.getBounds()) : poly.getBounds();
        }
        this.state.legend = [...colors.values()];
        this.state.counts = { beds, used };
        this.state.empty = !bounds;
        if (fit) {
            if (bounds) {
                this.map.fitBounds(bounds, { padding: [30, 30], maxZoom: 21 });
            } else {
                const center = await companyCenter(this.orm);
                this.map.setView(center || [20, 0], center ? 17 : 2);
            }
        }
    }

    openRecord(resModel, resId) {
        this.action.doAction({ type: "ir.actions.act_window", res_model: resModel, res_id: resId, views: [[false, "form"]] });
    }

    openGardens() {
        this.action.doAction("farm.action_gardens_beds");
    }
}

registry.category("actions").add("farm_map", FarmMapAction);
