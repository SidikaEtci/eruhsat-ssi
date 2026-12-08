/**
 * Ortak arayüz ayarları: marka, ilçe listesi, ruhsat no örneği (yalnızca Konya).
 */
const AppSettings = (() => {
    let settings = null;

    async function load() {
        if (!settings) {
            const response = await fetch('/api/settings');
            settings = await response.json();
        }
        return settings;
    }

    function get() {
        return settings;
    }

    function applyBranding() {
        const title = settings.app_name;
        document.title = title;
        document.querySelectorAll('[data-city-title]').forEach((el) => {
            el.textContent = title;
        });
        document.querySelectorAll('[data-city-subtitle]').forEach((el) => {
            el.textContent = `${settings.issuer_name} — Blockchain-Based Digital License Management`;
        });
    }

    function populateDistrictSelect(selectId = 'regionSelect') {
        const select = document.getElementById(selectId);
        if (!select) {
            return;
        }
        select.innerHTML =
            '<option value="">Select...</option>' +
            settings.districts.map((d) => `<option value="${d}">${d}</option>`).join('');
    }

    function updateLicensePlaceholders() {
        document.querySelectorAll('[data-license-placeholder]').forEach((el) => {
            el.placeholder = `e.g. ${settings.license_id_example}`;
        });
    }

    async function init() {
        await load();
        applyBranding();
        populateDistrictSelect();
        updateLicensePlaceholders();
        return settings;
    }

    return { init, load, get };
})();
