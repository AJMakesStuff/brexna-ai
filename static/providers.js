// AI provider selection and settings.
(function () {
    const byId = id => document.getElementById(id);
    const providerSelect = byId('provider-select');
    const modelSelect = byId('model-select');
    const effortSelect = byId('effort-select');
    const effortField = byId('effort-field');
    const status = byId('provider-status');
    const notice = byId('provider-notice');
    const settingsButton = byId('provider-settings-button');
    const modal = byId('provider-settings-modal');
    const list = byId('provider-list');
    const feedback = byId('provider-feedback');
    const refreshButton = byId('refresh-providers-button');

    let providers = [];
    let serverDefault = null;
    let timeout = 180;
    let busy = false;
    let testing = false;
    let opener = settingsButton;

    function read(key) {
        try { return localStorage.getItem(key) || ''; } catch { return ''; }
    }

    function write(key, value) {
        try {
            if (value) localStorage.setItem(key, value);
            else localStorage.removeItem(key);
        } catch { /* Preferences are optional. */ }
    }

    const find = id => providers.find(provider => provider.id === id);
    const current = () => find(read('brexnaProvider')) || find(serverDefault);
    const modelOf = provider => read(`brexnaModel:${provider.id}`) || 'default';

    function effortsFor(provider) {
        const model = modelOf(provider) === 'default' ? provider.configuredModel : modelOf(provider);
        return provider.modelEfforts[model] || provider.efforts;
    }

    function effortOf(provider) {
        const saved = read(`brexnaEffort:${provider.id}`);
        return provider.capabilities.reasoningEffort && effortsFor(provider).includes(saved) ? saved : 'default';
    }

    function element(tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined) node.textContent = text;
        return node;
    }

    function fill(select, options, value) {
        select.replaceChildren(...options.map(([key, label, disabled]) => {
            const option = element('option', '', label);
            option.value = key;
            option.disabled = Boolean(disabled);
            return option;
        }));
        select.value = value;
    }

    function modelOptions(provider) {
        const configured = provider.configuredModel;
        const options = [['default', configured ? `Configured: ${configured}` : 'Provider default']];
        provider.models.forEach(model => options.push([model.id, model.label]));
        const saved = modelOf(provider);
        if (!options.some(([key]) => key === saved)) options.push([saved, saved]);
        return options;
    }

    function stateLabel(provider) {
        if (!provider.installed) return 'Not installed';
        if (!provider.available) return 'Unavailable';
        if (provider.authenticated === false) return 'Sign-in required';
        // Only a confirmed sign-in is ready; null means Brexna could not tell.
        return provider.authenticated === true ? 'Ready' : 'Sign-in not confirmed';
    }

    function stateName(provider) {
        if (!provider.available) return 'unavailable';
        return provider.authenticated === true ? 'ready' : 'warning';
    }

    function renderBar() {
        const provider = current();
        if (!providers.length || !provider) {
            fill(providerSelect, [['', 'No provider']], '');
            fill(modelSelect, [['default', 'Provider default']], 'default');
            providerSelect.disabled = modelSelect.disabled = true;
            effortField.hidden = true;
        } else {
            fill(providerSelect, providers.map(item => [item.id,
                item.available ? item.name : `${item.name} (${stateLabel(item).toLowerCase()})`,
                !item.installed && item.id !== provider.id]), provider.id);
            const models = modelOptions(provider);
            if (provider.capabilities.modelSelection) models.push(['__custom__', 'Custom model…']);
            fill(modelSelect, models, modelOf(provider));
            providerSelect.disabled = busy;
            modelSelect.disabled = busy || !provider.capabilities.modelSelection;
            effortField.hidden = !(provider.capabilities.reasoningEffort && effortsFor(provider).length);
            fill(effortSelect, [['default', 'Default'], ...effortsFor(provider).map(item => [item, item])],
                effortOf(provider));
            effortSelect.disabled = busy;
        }
        status.dataset.state = provider ? stateName(provider) : 'unavailable';
        status.title = provider ? `${provider.name}: ${stateLabel(provider)}` : 'No provider available';
        status.setAttribute('aria-label', status.title);
        let message = '';
        if (providers.length && !providers.some(item => item.installed)) {
            message = 'No AI CLI is installed. Open AI Settings for setup steps, then refresh providers.';
        } else if (provider && !provider.available) {
            message = `${provider.name}: ${provider.reason}`;
        } else if (provider && provider.authenticated === false) {
            message = `${provider.name}: ${provider.authDetail}`;
        } else if (provider && provider.authenticated !== true) {
            message = `${provider.name}: sign-in not confirmed. Use Test connection in AI Settings to check it.`;
        }
        notice.textContent = message;
        notice.hidden = !message;
    }

    function chooseModel(provider, value) {
        write(`brexnaModel:${provider.id}`, value === 'default' ? '' : value);
        render();
    }

    function labelled(text, control, key) {
        const label = element('label', 'provider-control');
        control.dataset.key = key;
        label.append(element('span', '', text), control);
        return label;
    }

    function button(text, key, handler, disabled) {
        const node = element('button', 'action-button', text);
        node.type = 'button';
        node.dataset.key = key;
        node.disabled = Boolean(disabled);
        node.addEventListener('click', handler);
        return node;
    }

    function card(provider) {
        const selected = current()?.id === provider.id;
        const section = element('section', 'provider-card');
        const heading = element('div', 'provider-heading');
        const dot = element('span', 'provider-dot');
        dot.dataset.state = stateName(provider);
        dot.setAttribute('aria-hidden', 'true');
        heading.append(dot, element('h3', '', provider.name));
        if (selected) heading.append(element('span', 'provider-badge', 'Default'));
        if (serverDefault === provider.id) heading.append(element('span', 'provider-badge', 'Server default'));
        section.append(heading);

        const capabilityNames = {
            streaming: 'Streaming', sessionResume: 'Session resume', systemInstructions: 'System instructions',
            modelSelection: 'Model selection', modelDiscovery: 'Model list', reasoningEffort: 'Reasoning effort'
        };
        const capabilities = Object.entries(capabilityNames)
            .filter(([key]) => provider.capabilities[key]).map(([, label]) => label);
        const details = element('dl', 'provider-details');
        [
            ['Status', stateLabel(provider)],
            ['Version', provider.version || '—'],
            ['Sign-in', provider.installed ? provider.authDetail : '—'],
            ['Executable', provider.path || 'Not found'],
            ['Model', modelOf(provider) === 'default'
                ? provider.configuredModel || 'Provider default' : modelOf(provider)],
            ['Supports', capabilities.join(', ') || '—']
        ].forEach(([term, value]) => details.append(element('dt', '', term), element('dd', '', value)));
        section.append(details);
        if (provider.reason) section.append(element('p', 'provider-reason', provider.reason));
        if (!provider.installed) return section;

        if (provider.available && provider.capabilities.modelSelection) {
            const select = element('select');
            fill(select, modelOptions(provider), modelOf(provider));
            select.addEventListener('change', () => chooseModel(provider, select.value));
            section.append(labelled('Model', select, `model-${provider.id}`));

            const row = element('div', 'provider-custom');
            const input = element('input');
            input.type = 'text';
            input.maxLength = 100;
            input.placeholder = 'Model identifier';
            input.autocomplete = 'off';
            input.spellcheck = false;
            const apply = () => {
                const value = input.value.trim();
                if (!/^[A-Za-z0-9][A-Za-z0-9._:/@[\]-]{0,99}$/.test(value)) {
                    feedback.textContent = 'Enter a model identifier using letters, numbers and . _ : / @ - [ ]';
                    return;
                }
                feedback.textContent = `${provider.name} will use ${value}.`;
                chooseModel(provider, value);
            };
            input.addEventListener('keydown', event => {
                if (event.key === 'Enter') { event.preventDefault(); apply(); }
            });
            row.append(labelled('Custom model', input, `custom-${provider.id}`),
                button('Use', `use-${provider.id}`, apply));
            section.append(row);
        }
        if (provider.available && provider.capabilities.reasoningEffort && effortsFor(provider).length) {
            const select = element('select');
            fill(select, [['default', 'Default'], ...effortsFor(provider).map(item => [item, item])],
                effortOf(provider));
            select.addEventListener('change', () => {
                write(`brexnaEffort:${provider.id}`, select.value === 'default' ? '' : select.value);
                render();
            });
            section.append(labelled('Reasoning effort', select, `effort-${provider.id}`));
        }
        const actions = element('div', 'provider-actions');
        actions.append(
            button('Set as default', `default-${provider.id}`, () => {
                write('brexnaProvider', provider.id);
                feedback.textContent = `${provider.name} is now your default provider.`;
                render();
            }, selected || !provider.available || busy),
            button('Test connection', `test-${provider.id}`, () => test(provider),
                !provider.available || testing || busy));
        section.append(actions);
        return section;
    }

    function render() {
        renderBar();
        if (!modal.classList.contains('visible')) return;
        const key = document.activeElement?.dataset?.key;
        list.replaceChildren(...providers.map(card));
        if (key) {
            const target = modal.querySelector(`[data-key="${key}"]`);
            (target && !target.disabled ? target : modal.querySelector('.modal-close-button')).focus();
        }
    }

    async function request(url, options) {
        const response = await fetch(url, options);
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(data.error || `The server returned status ${response.status}.`);
        return data;
    }

    const post = body => ({
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body)
    });

    async function load(refresh = false) {
        refreshButton.disabled = true;
        if (refresh) feedback.textContent = 'Looking for installed AI CLI tools…';
        try {
            const data = await request(refresh ? '/api/providers/refresh' : '/api/providers',
                refresh ? post({}) : undefined);
            providers = data.providers;
            serverDefault = data.default;
            timeout = data.timeout;
            if (refresh) feedback.textContent = 'Providers refreshed.';
            render();
        } catch (error) {
            feedback.textContent = `Could not load providers. ${error.message}`;
            notice.textContent = feedback.textContent;
            notice.hidden = false;
        } finally {
            refreshButton.disabled = false;
        }
    }

    async function test(provider) {
        testing = true;
        feedback.textContent = `Testing ${provider.name}…`;
        render();
        let result;
        try {
            const model = modelOf(provider);
            result = (await request(`/api/providers/${provider.id}/test`,
                post({ model, reasoningEffort: effortOf(provider) }))).message;
        } catch (error) {
            result = error.message;
        }
        testing = false;
        await load();
        feedback.textContent = result;
        render();
    }

    function open(event) {
        opener = event?.currentTarget || settingsButton;
        feedback.textContent = '';
        modal.classList.add('visible');
        document.body.style.overflow = 'hidden';
        render();
        requestAnimationFrame(() => modal.querySelector('.modal-close-button').focus());
    }

    function close() {
        modal.classList.remove('visible');
        document.body.style.overflow = '';
        opener.focus();
    }

    providerSelect.addEventListener('change', () => {
        write('brexnaProvider', providerSelect.value);
        render();
    });
    modelSelect.addEventListener('change', () => {
        const provider = current();
        if (modelSelect.value !== '__custom__') return chooseModel(provider, modelSelect.value);
        modelSelect.value = modelOf(provider);
        open();
        requestAnimationFrame(() => modal.querySelector(`[data-key="custom-${provider.id}"]`)?.focus());
    });
    effortSelect.addEventListener('change', () => {
        write(`brexnaEffort:${current().id}`, effortSelect.value === 'default' ? '' : effortSelect.value);
        render();
    });
    settingsButton.addEventListener('click', open);
    refreshButton.addEventListener('click', () => load(true));
    modal.querySelectorAll('[data-close]').forEach(node => node.addEventListener('click', close));
    modal.addEventListener('click', event => { if (event.target === modal) close(); });

    renderBar();
    notice.hidden = true;
    load();

    window.BrexnaProviders = {
        // Fields added to a chat request. The server applies its own defaults when empty.
        selection() {
            const provider = current();
            if (!provider) return {};
            // A saved model is ignored if this CLI version can no longer select one.
            const model = provider.capabilities.modelSelection ? modelOf(provider) : 'default';
            return { provider: provider.id, model, reasoningEffort: effortOf(provider) };
        },
        name: () => current()?.name || 'The AI provider',
        timeout: () => timeout,
        refresh: () => load(),
        setBusy(value) { busy = value; settingsButton.disabled = value; render(); }
    };
})();
