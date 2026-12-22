(() => {
    "use strict";

    const STORAGE_UE_KEY = "kmetijska_selected_ue_v2";
    const OFFERS_URL = "api/v1/offers.json";
    const PARCELS_GEOJSON_URL = "api/v1/parcels.geojson";
    const SLOVENIA_CENTER = [46.1512, 14.9955];

    const state = {
        offers: [],
        filtered: [],
        selectedUe: new Set(),
        expandedId: null,
        view: "table",
        sortKey: "published_date",
        sortDir: "desc",
        detailMaps: new Map(),
        geometriesByKey: null,
        geometriesPromise: null,
        overviewMap: null,
        overviewCluster: null,
    };

    const el = {
        statActive: document.getElementById("statActive"),
        statPrice: document.getElementById("statPrice"),
        statMap: document.getElementById("statMap"),
        statUpdated: document.getElementById("statUpdated"),
        viewTableBtn: document.getElementById("viewTableBtn"),
        viewMapBtn: document.getElementById("viewMapBtn"),
        tableSection: document.getElementById("tableSection"),
        mapSection: document.getElementById("mapSection"),
        statusBanner: document.getElementById("statusBanner"),
        offersBody: document.getElementById("offersBody"),
        emptyState: document.getElementById("emptyState"),
        visibleCount: document.getElementById("visibleCount"),
        totalCount: document.getElementById("totalCount"),
        mapCount: document.getElementById("mapCount"),
        ueFilterButton: document.getElementById("ueFilterButton"),
        ueFilterDropdown: document.getElementById("ueFilterDropdown"),
        ueFilterLabel: document.getElementById("ueFilterLabel"),
        ueSearchInput: document.getElementById("ueSearchInput"),
        ueOptionsList: document.getElementById("ueOptionsList"),
        selectAllUeBtn: document.getElementById("selectAllUeBtn"),
        clearAllUeBtn: document.getElementById("clearAllUeBtn"),
        searchInput: document.getElementById("searchInput"),
        typeSelect: document.getElementById("typeSelect"),
        sortSelect: document.getElementById("sortSelect"),
        priceMin: document.getElementById("priceMin"),
        priceMax: document.getElementById("priceMax"),
        areaMin: document.getElementById("areaMin"),
        areaMax: document.getElementById("areaMax"),
        hideBuyerKnown: document.getElementById("hideBuyerKnown"),
        onlyWithMap: document.getElementById("onlyWithMap"),
        resetBtn: document.getElementById("resetBtn"),
    };

    function escapeHtml(value) {
        if (value === null || value === undefined) return "";
        return String(value)
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;")
            .replace(/'/g, "&#39;");
    }

    function safeUrl(url) {
        if (!url) return "";
        try {
            const parsed = new URL(url, window.location.origin);
            if (parsed.protocol === "https:" || parsed.protocol === "http:") {
                return parsed.href;
            }
        } catch (_) {
            return "";
        }
        return "";
    }

    function formatEur(value) {
        if (value === null || value === undefined || Number.isNaN(value)) return "–";
        return new Intl.NumberFormat("sl-SI", {
            style: "currency",
            currency: "EUR",
            maximumFractionDigits: value % 1 === 0 ? 0 : 2,
        }).format(value);
    }

    function formatArea(areaM2) {
        if (areaM2 === null || areaM2 === undefined || areaM2 <= 0) return "–";
        if (areaM2 >= 10000) {
            return `${new Intl.NumberFormat("sl-SI", { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(areaM2 / 10000)} ha`;
        }
        return `${new Intl.NumberFormat("sl-SI").format(areaM2)} m²`;
    }

    function formatDate(iso) {
        if (!iso) return "–";
        const parts = String(iso).split("-");
        if (parts.length !== 3) return iso;
        return `${parseInt(parts[2], 10)}. ${parseInt(parts[1], 10)}. ${parts[0]}`;
    }

    function formatDateTime(iso) {
        if (!iso) return "–";
        const d = new Date(iso);
        if (Number.isNaN(d.getTime())) return iso;
        return new Intl.DateTimeFormat("sl-SI", {
            day: "2-digit",
            month: "2-digit",
            year: "numeric",
            hour: "2-digit",
            minute: "2-digit",
        }).format(d);
    }

    function offerTypeBadge(type) {
        const labels = {
            prodaja: "Prodaja",
            zakup: "Zakup",
            menjava: "Menjava",
            unknown: "–",
        };
        const t = labels[type] ? type : "unknown";
        return `<span class="badge badge-${t}">${escapeHtml(labels[t])}</span>`;
    }

    function expiryBadge(daysLeft, validUntil) {
        if (daysLeft === null || daysLeft === undefined) {
            return validUntil ? escapeHtml(formatDate(validUntil)) : "–";
        }
        let cls = "badge-ok";
        let label = `${daysLeft} dni`;
        if (daysLeft <= 0) {
            cls = "badge-urgent";
            label = "Zadnji dan";
        } else if (daysLeft === 1) {
            cls = "badge-urgent";
            label = "1 dan";
        } else if (daysLeft <= 3) {
            cls = "badge-urgent";
        } else if (daysLeft <= 7) {
            cls = "badge-soon";
        }
        return `<span class="badge ${cls}" title="Veljavno do ${escapeHtml(formatDate(validUntil))}">${escapeHtml(label)}</span>`;
    }

    function koDisplay(offer) {
        if (!offer.kos || offer.kos.length === 0) return "–";
        if (offer.kos.length === 1) {
            const k = offer.kos[0];
            return k.name ? `${k.code} – ${k.name}` : k.code;
        }
        const first = offer.kos[0];
        const firstLabel = first.name ? `${first.code} – ${first.name}` : first.code;
        return `${firstLabel} (+${offer.kos.length - 1})`;
    }

    function buildBaseLayers() {
        const osm = L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
            maxZoom: 19,
            attribution: "&copy; OpenStreetMap",
        });
        const dof = L.tileLayer.wms("https://ipi.eprostor.gov.si/wms-si-gurs-dts/wms", {
            layers: "SI.GURS.ZPDZ:DOF025_3857",
            format: "image/jpeg",
            transparent: false,
            version: "1.3.0",
            maxZoom: 20,
            attribution: "&copy; GURS (DOF025)",
        });
        return { osm, dof };
    }

    function loadSavedUe() {
        try {
            const raw = localStorage.getItem(STORAGE_UE_KEY);
            if (!raw) return;
            const parsed = JSON.parse(raw);
            if (Array.isArray(parsed)) {
                state.selectedUe = new Set(parsed.map(String));
            }
        } catch (_) {
            // ignore storage errors
        }
    }

    function saveSelectedUe() {
        try {
            localStorage.setItem(STORAGE_UE_KEY, JSON.stringify([...state.selectedUe]));
        } catch (_) {
            // ignore storage errors
        }
    }

    function updateUeLabel() {
        const n = state.selectedUe.size;
        if (n === 0) {
            el.ueFilterLabel.textContent = "Vse upravne enote";
        } else if (n === 1) {
            el.ueFilterLabel.textContent = [...state.selectedUe][0];
        } else {
            el.ueFilterLabel.textContent = `${n} izbranih UE`;
        }
    }

    function populateUeOptions() {
        const counts = new Map();
        for (const o of state.offers) {
            const ue = o.ue || "Neznana UE";
            counts.set(ue, (counts.get(ue) || 0) + 1);
        }
        const sortedUes = [...counts.keys()].sort((a, b) => a.localeCompare(b, "sl"));
        el.ueOptionsList.innerHTML = sortedUes
            .map((ue) => {
                const checked = state.selectedUe.has(ue) ? "checked" : "";
                return `<label class="dropdown-item" data-ue-name="${escapeHtml(ue.toLowerCase())}">
                    <input type="checkbox" class="ue-checkbox" value="${escapeHtml(ue)}" ${checked}>
                    <span>${escapeHtml(ue)}</span>
                    <span class="ue-count">${counts.get(ue)}</span>
                </label>`;
            })
            .join("");
        updateUeLabel();
    }

    function buildSearchHaystack(offer) {
        if (offer._search) return offer._search;
        const koParts = (offer.kos || []).map((k) => `${k.code} ${k.name || ""}`).join(" ");
        const parcelParts = (offer.parcels || [])
            .map((p) => `${p.parcel_number || ""} ${p.land_use || ""}`)
            .join(" ");
        offer._search = [
            offer.notice_number,
            offer.ue,
            offer.institution,
            koParts,
            parcelParts,
            offer.notes || "",
        ]
            .join(" ")
            .toLowerCase();
        return offer._search;
    }

    function getSortComparator() {
        const { sortKey, sortDir } = state;
        const mul = sortDir === "asc" ? 1 : -1;
        return (a, b) => {
            let va = a[sortKey];
            let vb = b[sortKey];
            if (sortKey === "published_date") {
                va = va || "";
                vb = vb || "";
                if (va === vb) return (parseInt(a.id, 10) - parseInt(b.id, 10)) * mul;
                return va < vb ? -1 * mul : 1 * mul;
            }
            const aMissing = va === null || va === undefined;
            const bMissing = vb === null || vb === undefined;
            if (aMissing && bMissing) return 0;
            if (aMissing) return 1;
            if (bMissing) return -1;
            return (va - vb) * mul;
        };
    }

    function applyFilters() {
        const query = el.searchInput.value.trim().toLowerCase();
        const typeFilter = el.typeSelect.value;
        const minPrice = el.priceMin.value === "" ? null : parseFloat(el.priceMin.value);
        const maxPrice = el.priceMax.value === "" ? null : parseFloat(el.priceMax.value);
        const minArea = el.areaMin.value === "" ? null : parseFloat(el.areaMin.value);
        const maxArea = el.areaMax.value === "" ? null : parseFloat(el.areaMax.value);
        const hideBuyer = el.hideBuyerKnown.checked;
        const onlyMap = el.onlyWithMap.checked;

        const filtered = state.offers.filter((offer) => {
            const ue = offer.ue || "Neznana UE";
            if (state.selectedUe.size > 0 && !state.selectedUe.has(ue)) return false;
            if (typeFilter !== "all" && offer.offer_type !== typeFilter) return false;
            if (hideBuyer && offer.buyer_known === true) return false;
            if (onlyMap && !offer.has_map) return false;
            if (query && !buildSearchHaystack(offer).includes(query)) return false;

            if (minPrice !== null) {
                if (offer.total_price_eur === null || offer.total_price_eur < minPrice) return false;
            }
            if (maxPrice !== null) {
                if (offer.total_price_eur === null || offer.total_price_eur > maxPrice) return false;
            }
            if (minArea !== null) {
                if (offer.total_area_m2 === null || offer.total_area_m2 < minArea) return false;
            }
            if (maxArea !== null) {
                if (offer.total_area_m2 === null || offer.total_area_m2 > maxArea) return false;
            }
            return true;
        });

        filtered.sort(getSortComparator());
        state.filtered = filtered;

        el.visibleCount.textContent = String(filtered.length);
        el.totalCount.textContent = String(state.offers.length);

        if (state.view === "table") {
            renderTable();
        } else {
            renderOverviewMap();
        }
    }

    function destroyDetailMaps() {
        for (const map of state.detailMaps.values()) {
            map.remove();
        }
        state.detailMaps.clear();
    }

    function buildDetailsHtml(offer) {
        const koLabels = (offer.kos || [])
            .map((k) => (k.name ? `${k.code} – ${k.name}` : k.code))
            .join(", ");
        const areaNote = offer.area_source === "gurs" ? " (GURS)" : offer.area_source === "pdf" ? " (PDF)" : "";
        const buyerLabel =
            offer.buyer_known === true
                ? '<span class="badge badge-buyer">Kupec znan</span>'
                : offer.buyer_known === false
                  ? "Kupec ni znan"
                  : "Ni navedeno";

        const parcelsHtml =
            offer.parcels && offer.parcels.length > 0
                ? `<table class="parcels-table">
                    <thead>
                        <tr>
                            <th>KO</th>
                            <th>Parcela</th>
                            <th>Delež</th>
                            <th class="num">Površina</th>
                            <th class="num">Cena</th>
                            <th>Raba</th>
                            <th>GURS</th>
                        </tr>
                    </thead>
                    <tbody>
                        ${offer.parcels
                            .map((p) => {
                                const area = p.gurs_area_m2 || p.area_m2;
                                return `<tr>
                                    <td>${escapeHtml(p.ko_code || "–")}</td>
                                    <td><strong>${escapeHtml(p.parcel_number)}</strong></td>
                                    <td>${escapeHtml(p.share || "–")}</td>
                                    <td class="num">${escapeHtml(formatArea(area))}</td>
                                    <td class="num">${escapeHtml(formatEur(p.price_eur))}</td>
                                    <td>${escapeHtml(p.land_use || "–")}</td>
                                    <td>${p.gurs_verified ? "✓" : "–"}</td>
                                </tr>`;
                            })
                            .join("")}
                    </tbody>
                </table>`
                : `<p class="muted" style="margin:0.35rem 0 0;font-size:0.83rem;">${
                      offer.has_extraction
                          ? "Parcele niso bile prepoznane iz dokumenta."
                          : "PDF dokument še čaka na obdelavo."
                  }</p>`;

        const detailHref = safeUrl(offer.detail_url);
        const pdfHref = safeUrl(offer.pdf_url);
        const gmapsHref =
            typeof offer.lat === "number" && typeof offer.lng === "number"
                ? `https://www.google.com/maps?q=${encodeURIComponent(`${offer.lat},${offer.lng}`)}`
                : "";

        const mapPanel = offer.has_map
            ? `<div class="detail-panel">
                <h3>Zemljevid parcel (GURS)</h3>
                <div id="detail-map-${escapeHtml(offer.id)}" class="detail-map"></div>
            </div>`
            : "";

        return `<div class="details-grid ${offer.has_map ? "" : "no-map"}">
            ${mapPanel}
            <div class="detail-panel">
                <h3>Podrobnosti objave</h3>
                <dl class="detail-dl">
                    <dt>Št. dokumenta</dt><dd>${escapeHtml(offer.notice_number)}</dd>
                    <dt>Institucija</dt><dd>${escapeHtml(offer.institution || offer.ue || "–")}</dd>
                    <dt>Katastrske občine</dt><dd>${escapeHtml(koLabels || "–")}</dd>
                    <dt>Skupna cena</dt><dd>${escapeHtml(formatEur(offer.total_price_eur))}</dd>
                    <dt>Skupna površina</dt><dd>${escapeHtml(formatArea(offer.total_area_m2))}${escapeHtml(areaNote)}</dd>
                    <dt>Cena / m²</dt><dd>${offer.price_per_m2 ? escapeHtml(`${formatEur(offer.price_per_m2)}/m²`) : "–"}</dd>
                    <dt>Kupec</dt><dd>${buyerLabel}</dd>
                    <dt>Objavljeno</dt><dd>${escapeHtml(formatDate(offer.published_date))} (velja do ${escapeHtml(formatDate(offer.valid_until))})</dd>
                    ${offer.notes ? `<dt>Opomba</dt><dd>${escapeHtml(offer.notes)}</dd>` : ""}
                </dl>
                <h3>Parcele (${offer.parcel_count || 0})</h3>
                ${parcelsHtml}
                <div class="detail-links">
                    ${detailHref ? `<a class="btn btn-secondary" href="${escapeHtml(detailHref)}" target="_blank" rel="noopener noreferrer">Odpri na e-Upravi</a>` : ""}
                    ${pdfHref ? `<a class="btn btn-pdf" href="${escapeHtml(pdfHref)}" target="_blank" rel="noopener noreferrer">Odpri PDF</a>` : ""}
                    ${gmapsHref ? `<a class="btn btn-secondary" href="${escapeHtml(gmapsHref)}" target="_blank" rel="noopener noreferrer">Google Zemljevidi</a>` : ""}
                </div>
            </div>
        </div>`;
    }

    async function ensureParcelGeometries() {
        if (state.geometriesByKey) return state.geometriesByKey;
        if (!state.geometriesPromise) {
            state.geometriesPromise = fetch(PARCELS_GEOJSON_URL, { cache: "no-store" })
                .then((resp) => {
                    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
                    return resp.json();
                })
                .then((fc) => {
                    const map = new Map();
                    for (const feat of fc.features || []) {
                        const key = feat && feat.properties && feat.properties.parcel_key;
                        if (key && feat.geometry) {
                            map.set(key, feat.geometry);
                        }
                    }
                    state.geometriesByKey = map;
                    return map;
                })
                .catch((err) => {
                    state.geometriesPromise = null;
                    throw err;
                });
        }
        return state.geometriesPromise;
    }

    async function initDetailMap(offer) {
        if (!offer.has_map) return;
        const container = document.getElementById(`detail-map-${offer.id}`);
        if (!container) return;

        let geometriesByKey;
        try {
            geometriesByKey = await ensureParcelGeometries();
        } catch (err) {
            if (state.expandedId === offer.id && container.isConnected) {
                container.textContent = `Napaka pri nalaganju geometrij (${err.message}).`;
            }
            return;
        }
        // User may have collapsed or switched rows while GeoJSON was loading.
        if (state.expandedId !== offer.id || !container.isConnected) return;

        const { osm, dof } = buildBaseLayers();
        const map = L.map(container, { layers: [osm] });
        L.control.layers({ OpenStreetMap: osm, "GURS Ortofoto (DOF025)": dof }).addTo(map);

        const group = L.featureGroup().addTo(map);
        for (const p of offer.parcels || []) {
            const geometry = p.key ? geometriesByKey.get(p.key) : null;
            if (!geometry) continue;
            const layer = L.geoJSON(geometry, {
                style: {
                    color: "#166534",
                    weight: 2,
                    fillColor: "#22c55e",
                    fillOpacity: 0.35,
                },
            });
            const area = p.gurs_area_m2 || p.area_m2;
            const popup = `<div class="popup-content">
                <strong>Parcela ${escapeHtml(p.parcel_number)}</strong>
                KO: ${escapeHtml(p.ko_code || "–")} ${escapeHtml(p.ko_name || "")}<br>
                Površina: ${escapeHtml(formatArea(area))}<br>
                ${p.share ? `Delež: ${escapeHtml(p.share)}<br>` : ""}
                ${p.land_use ? `Raba: ${escapeHtml(p.land_use)}` : ""}
            </div>`;
            layer.bindPopup(popup);
            layer.addTo(group);
        }

        if (group.getLayers().length > 0) {
            map.fitBounds(group.getBounds(), { padding: [24, 24], maxZoom: 18 });
        } else if (Array.isArray(offer.bbox) && offer.bbox.length === 4) {
            const [minLng, minLat, maxLng, maxLat] = offer.bbox;
            map.fitBounds(
                [
                    [minLat, minLng],
                    [maxLat, maxLng],
                ],
                { padding: [24, 24], maxZoom: 18 }
            );
        } else if (typeof offer.lat === "number" && typeof offer.lng === "number") {
            map.setView([offer.lat, offer.lng], 15);
        } else {
            map.setView(SLOVENIA_CENTER, 8);
        }
        state.detailMaps.set(offer.id, map);
    }

    function renderTable() {
        destroyDetailMaps();

        if (state.filtered.length === 0) {
            el.offersBody.innerHTML = "";
            el.emptyState.classList.remove("hidden");
            return;
        }
        el.emptyState.classList.add("hidden");

        const parts = [];
        for (const offer of state.filtered) {
            const isExpanded = state.expandedId === offer.id;
            const pdfHref = safeUrl(offer.pdf_url);
            const buyerChip =
                offer.buyer_known === true ? '<span class="badge badge-buyer">Kupec znan</span>' : "";
            const ppm2 = offer.price_per_m2 ? `${offer.price_per_m2.toFixed(2).replace(".", ",")} €` : "–";

            parts.push(
                `<tr class="offer-row ${isExpanded ? "expanded" : ""}" data-offer-id="${escapeHtml(offer.id)}">
                    <td><span class="expand-btn" aria-hidden="true">${offer.has_map ? "🗺" : "▶"}</span></td>
                    <td><span class="doc-number">${escapeHtml(offer.notice_number)}</span></td>
                    <td>${escapeHtml(offer.ue || "–")}</td>
                    <td>${escapeHtml(koDisplay(offer))}</td>
                    <td>${offerTypeBadge(offer.offer_type)}${buyerChip}</td>
                    <td class="num"><strong>${escapeHtml(formatEur(offer.total_price_eur))}</strong></td>
                    <td class="num">${escapeHtml(formatArea(offer.total_area_m2))}</td>
                    <td class="num">${escapeHtml(ppm2)}</td>
                    <td class="num">${offer.parcel_count > 0 ? offer.parcel_count : "–"}</td>
                    <td>${escapeHtml(formatDate(offer.published_date))}</td>
                    <td>${expiryBadge(offer.days_left, offer.valid_until)}</td>
                    <td class="no-row-toggle">
                        ${pdfHref ? `<a class="btn btn-pdf" href="${escapeHtml(pdfHref)}" target="_blank" rel="noopener noreferrer">PDF</a>` : "–"}
                    </td>
                </tr>`
            );

            if (isExpanded) {
                parts.push(
                    `<tr class="details-row"><td colspan="12">${buildDetailsHtml(offer)}</td></tr>`
                );
            }
        }

        el.offersBody.innerHTML = parts.join("");

        if (state.expandedId) {
            const expandedOffer = state.filtered.find((o) => o.id === state.expandedId);
            if (expandedOffer && expandedOffer.has_map) {
                requestAnimationFrame(() => initDetailMap(expandedOffer));
            }
        }
    }

    function ensureOverviewMap() {
        if (state.overviewMap) return;
        const { osm, dof } = buildBaseLayers();
        const map = L.map("overviewMap", { layers: [osm] }).setView(SLOVENIA_CENTER, 8);
        L.control.layers({ OpenStreetMap: osm, "GURS Ortofoto (DOF025)": dof }).addTo(map);
        const cluster = L.markerClusterGroup({ maxClusterRadius: 45 });
        map.addLayer(cluster);
        state.overviewMap = map;
        state.overviewCluster = cluster;
    }

    function renderOverviewMap() {
        ensureOverviewMap();
        const cluster = state.overviewCluster;
        cluster.clearLayers();

        const withCoords = state.filtered.filter(
            (o) => typeof o.lat === "number" && typeof o.lng === "number"
        );
        el.mapCount.textContent = String(withCoords.length);

        for (const o of withCoords) {
            const marker = L.marker([o.lat, o.lng]);
            const pdfHref = safeUrl(o.pdf_url);
            const detailHref = safeUrl(o.detail_url);
            const popup = `<div class="popup-content">
                <strong>${escapeHtml(koDisplay(o))}</strong>
                UE: ${escapeHtml(o.ue || "–")}<br>
                Cena: ${escapeHtml(formatEur(o.total_price_eur))}<br>
                Površina: ${escapeHtml(formatArea(o.total_area_m2))}<br>
                ${o.price_per_m2 ? `Cena/m²: ${escapeHtml(o.price_per_m2.toFixed(2).replace(".", ","))} €/m²<br>` : ""}
                Veljavno do: ${escapeHtml(formatDate(o.valid_until))}<br>
                ${o.buyer_known === true ? '<span class="badge badge-buyer">Kupec znan</span>' : ""}
                <div class="popup-links">
                    ${detailHref ? `<a href="${escapeHtml(detailHref)}" target="_blank" rel="noopener noreferrer">e-Uprava</a>` : ""}
                    ${pdfHref ? `<a href="${escapeHtml(pdfHref)}" target="_blank" rel="noopener noreferrer">PDF</a>` : ""}
                </div>
            </div>`;
            marker.bindPopup(popup);
            cluster.addLayer(marker);
        }

        requestAnimationFrame(() => {
            state.overviewMap.invalidateSize();
            if (withCoords.length > 0) {
                state.overviewMap.fitBounds(cluster.getBounds(), { padding: [30, 30], maxZoom: 13 });
            }
        });
    }

    function setView(view) {
        state.view = view;
        const isTable = view === "table";
        el.viewTableBtn.classList.toggle("active", isTable);
        el.viewTableBtn.setAttribute("aria-selected", String(isTable));
        el.viewMapBtn.classList.toggle("active", !isTable);
        el.viewMapBtn.setAttribute("aria-selected", String(!isTable));
        el.tableSection.classList.toggle("hidden", !isTable);
        el.mapSection.classList.toggle("hidden", isTable);

        if (isTable) {
            renderTable();
        } else {
            renderOverviewMap();
        }
    }

    function bindEvents() {
        el.viewTableBtn.addEventListener("click", () => setView("table"));
        el.viewMapBtn.addEventListener("click", () => setView("map"));

        el.ueFilterButton.addEventListener("click", (e) => {
            e.stopPropagation();
            const isHidden = el.ueFilterDropdown.classList.toggle("hidden");
            el.ueFilterButton.setAttribute("aria-expanded", String(!isHidden));
        });

        document.addEventListener("click", (e) => {
            if (!el.ueFilterButton.contains(e.target) && !el.ueFilterDropdown.contains(e.target)) {
                el.ueFilterDropdown.classList.add("hidden");
                el.ueFilterButton.setAttribute("aria-expanded", "false");
            }
        });

        el.ueSearchInput.addEventListener("input", () => {
            const q = el.ueSearchInput.value.trim().toLowerCase();
            el.ueOptionsList.querySelectorAll(".dropdown-item").forEach((item) => {
                const name = item.getAttribute("data-ue-name") || "";
                item.classList.toggle("hidden", Boolean(q) && !name.includes(q));
            });
        });

        el.ueOptionsList.addEventListener("change", (e) => {
            if (!e.target.classList.contains("ue-checkbox")) return;
            if (e.target.checked) {
                state.selectedUe.add(e.target.value);
            } else {
                state.selectedUe.delete(e.target.value);
            }
            saveSelectedUe();
            updateUeLabel();
            applyFilters();
        });

        el.selectAllUeBtn.addEventListener("click", () => {
            el.ueOptionsList.querySelectorAll(".ue-checkbox").forEach((cb) => {
                cb.checked = true;
                state.selectedUe.add(cb.value);
            });
            saveSelectedUe();
            updateUeLabel();
            applyFilters();
        });

        el.clearAllUeBtn.addEventListener("click", () => {
            el.ueOptionsList.querySelectorAll(".ue-checkbox").forEach((cb) => {
                cb.checked = false;
            });
            state.selectedUe.clear();
            saveSelectedUe();
            updateUeLabel();
            applyFilters();
        });

        [el.searchInput, el.priceMin, el.priceMax, el.areaMin, el.areaMax].forEach((input) => {
            input.addEventListener("input", applyFilters);
        });
        [el.typeSelect, el.hideBuyerKnown, el.onlyWithMap].forEach((input) => {
            input.addEventListener("change", applyFilters);
        });

        el.sortSelect.addEventListener("change", () => {
            const map = {
                published_desc: ["published_date", "desc"],
                expiry_asc: ["days_left", "asc"],
                price_asc: ["total_price_eur", "asc"],
                price_desc: ["total_price_eur", "desc"],
                area_desc: ["total_area_m2", "desc"],
                ppm2_asc: ["price_per_m2", "asc"],
            };
            const [key, dir] = map[el.sortSelect.value] || ["published_date", "desc"];
            state.sortKey = key;
            state.sortDir = dir;
            applyFilters();
        });

        document.querySelectorAll(".offers-table th.sortable").forEach((th) => {
            th.addEventListener("click", () => {
                const key = th.getAttribute("data-sort");
                if (state.sortKey === key) {
                    state.sortDir = state.sortDir === "asc" ? "desc" : "asc";
                } else {
                    state.sortKey = key;
                    state.sortDir = key === "days_left" || key === "price_per_m2" ? "asc" : "desc";
                }
                applyFilters();
            });
        });

        el.offersBody.addEventListener("click", (e) => {
            if (e.target.closest(".btn-pdf")) return;
            const row = e.target.closest(".offer-row");
            if (!row) return;
            const id = row.getAttribute("data-offer-id");
            state.expandedId = state.expandedId === id ? null : id;
            renderTable();
        });

        el.resetBtn.addEventListener("click", () => {
            state.selectedUe.clear();
            saveSelectedUe();
            el.ueOptionsList.querySelectorAll(".ue-checkbox").forEach((cb) => {
                cb.checked = false;
            });
            el.ueSearchInput.value = "";
            el.ueOptionsList.querySelectorAll(".dropdown-item").forEach((item) => {
                item.classList.remove("hidden");
            });
            updateUeLabel();
            el.searchInput.value = "";
            el.typeSelect.value = "all";
            el.sortSelect.value = "published_desc";
            el.priceMin.value = "";
            el.priceMax.value = "";
            el.areaMin.value = "";
            el.areaMax.value = "";
            el.hideBuyerKnown.checked = false;
            el.onlyWithMap.checked = false;
            state.sortKey = "published_date";
            state.sortDir = "desc";
            applyFilters();
        });
    }

    async function init() {
        loadSavedUe();
        bindEvents();

        try {
            const resp = await fetch(OFFERS_URL, { cache: "no-store" });
            if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
            const payload = await resp.json();

            state.offers = Array.isArray(payload.offers) ? payload.offers : [];
            const stats = payload.stats || {};
            el.statActive.textContent = String(stats.total_active ?? state.offers.length);
            el.statPrice.textContent = String(stats.with_price ?? 0);
            el.statMap.textContent = String(stats.with_map ?? 0);
            el.statUpdated.textContent = formatDateTime(payload.generated_at);

            populateUeOptions();
            el.statusBanner.classList.add("hidden");
            el.tableSection.classList.remove("hidden");
            applyFilters();
        } catch (err) {
            el.statusBanner.classList.add("error");
            el.statusBanner.textContent = `Napaka pri nalaganju podatkov (${err.message}).`;
        }
    }

    init();
})();
