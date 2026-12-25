import './src/input.css';
import Alpine from 'alpinejs';
import connectionGateHtml from './html/connection-gate.html?raw';
import modalSettingsHtml from './html/modal-settings.html?raw';
import modalExcludesHtml from './html/modal-excludes.html?raw';
import modalAddGameHtml from './html/modal-add-game.html?raw';

// Expose Alpine on window for terminal.js and inline handlers
window.Alpine = Alpine;

// Import app.js (defines Alpine stores) and console scripts before injecting templates
import './static/app.js';
import './static/job_console.js';
import './static/terminal.js';

// Synchronously inject templates into target slots immediately
const inject = (id, html) => {
    const el = document.getElementById(id);
    if (el) {
        el.innerHTML = html;
    } else {
        console.error(`[loader] Mount slot #${id} not found`);
    }
};

// Run injections immediately since ES modules are deferred and DOM is fully built
inject("slot-connection-gate", connectionGateHtml);
inject("slot-modal-settings", modalSettingsHtml);
inject("slot-modal-excludes", modalExcludesHtml);
inject("slot-modal-add-game", modalAddGameHtml);

// Start Alpine after all modal templates have been injected
Alpine.start();
