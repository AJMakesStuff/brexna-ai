// brexna-ai/static/script.js
document.addEventListener('DOMContentLoaded', function () {
    const config = document.getElementById('chat-config');
    const PERSONALITIES_DATA = JSON.parse(config.dataset.personalities);
    const ENABLE_MULTIPLE_PERSONALITIES_JS = config.dataset.multiplePersonalities === 'true';

    // Always present elements
    const chatBox = document.getElementById('chat-box');
    const userInput = document.getElementById('user-input');
    const sendButton = document.getElementById('send-button');
    const micButton = document.getElementById('mic-button');
    const typingIndicator = document.getElementById('typing-indicator');
    const stopSpeakingButton = document.getElementById('stop-speaking-button');
    const stopGeneratingButton = document.getElementById('stop-generating-button');
    const providers = window.BrexnaProviders;

    const personalityModal = document.getElementById('personality-modal');
    const modalCloseButton = document.querySelector('.modal-close-button'); // Refers to personality modal's close button
    const savePersonalityButton = document.getElementById('save-personality-button');

    // Elements for personality selection and associated speech settings (may be null if disabled)
    const modalPersonalitySelect = document.getElementById('modal-personality-select');
    const changePersonalityButton = document.getElementById('change-personality-button');
    const modalVoiceSelectPersonalityModal = document.getElementById('modal-voice-select');
    const voiceSelectorContainerPersonalityModal = document.querySelector('#personality-modal .voice-selector');

    // These refer to the personality display label in the header. It's now conditionally rendered.
    const currentPersonalityDisplay = document.getElementById('current-personality-display');

    // New elements for the standalone speech settings modal (always present)
    const speechSettingsModal = document.getElementById('speech-settings-modal');
    const toggleSpeechSettingsButton = document.getElementById('toggle-speech-settings-button');
    const speechModalCloseButton = document.getElementById('speech-modal-close-button');
    const saveSpeechSettingsButton = document.getElementById('save-speech-settings-button');
    const modalVoiceSelectStandalone = document.getElementById('modal-voice-select-standalone');
    const voiceSelectorContainerStandalone = document.querySelector('#speech-settings-modal .voice-selector');

    const initialGreetingMarkup = chatBox.innerHTML;

    let recognition;
    let sending = false;
    let activeRequest = null;
    let voiceSessionActive = false;
    let playbackId = 0;
    let voices = [];
    let currentSelectedPersonality = 'brexna'; // Default to brexna

    let sessionId = crypto.randomUUID();

    const MAX_SPEECH_CHUNK_LENGTH = 500;
    const MAX_VOICE_CHECKS = 10;
    let voiceChecks = 0;

    // --- Utility Functions ---

    // Storage can be blocked by browser privacy settings; preferences are optional.
    function readSetting(key) {
        try { return localStorage.getItem(key); } catch { return null; }
    }

    function writeSetting(key, value) {
        try { localStorage.setItem(key, value); } catch { /* Not remembered. */ }
    }

    writeSetting('chatSessionId', sessionId);

    function updatePersonalityDisplay(personalityKey) {
        if (currentPersonalityDisplay) {
            if (ENABLE_MULTIPLE_PERSONALITIES_JS && typeof PERSONALITIES_DATA !== 'undefined' && PERSONALITIES_DATA[personalityKey]) {
                const personalityName = PERSONALITIES_DATA[personalityKey].name;
                currentPersonalityDisplay.textContent = `Current: ${personalityName}`;
            } else if (!ENABLE_MULTIPLE_PERSONALITIES_JS) {
                currentPersonalityDisplay.textContent = `Current: Brexna: Default`;
            }
        }
    }

    function populateVoiceList(targetSelectElement) {
        if (!('speechSynthesis' in window)) {
            return;
        }

        // Ensure targetSelectElement is not null
        if (!targetSelectElement) return;

        // Get the corresponding voice selector container for the given select element
        let voiceSelectorContainer;
        if (targetSelectElement === modalVoiceSelectPersonalityModal) {
            voiceSelectorContainer = voiceSelectorContainerPersonalityModal;
        } else if (targetSelectElement === modalVoiceSelectStandalone) {
            voiceSelectorContainer = voiceSelectorContainerStandalone;
        }

        // Speech is always enabled, so always show the voice selector
        if (voiceSelectorContainer) {
            voiceSelectorContainer.classList.add('visible');
        }

        voices = window.speechSynthesis.getVoices();
        targetSelectElement.innerHTML = '';

        const defaultOption = document.createElement('option');
        defaultOption.value = '';
        defaultOption.textContent = 'Default Browser Voice';
        targetSelectElement.appendChild(defaultOption);

        // null means no choice has been made; '' means the browser's default voice.
        const storedVoiceURI = readSetting('selectedVoiceURI');

        voices.forEach(voice => {
            const option = document.createElement('option');
            option.value = voice.voiceURI;
            option.textContent = `${voice.name} (${voice.lang})`;
            if (voice.default) {
                option.textContent += ' - Default';
            }
            targetSelectElement.appendChild(option);
        });

        // The saved choice is never overwritten here: voices may still be loading.
        let shown = storedVoiceURI;
        if (shown === null || (shown && !voices.some(voice => voice.voiceURI === shown))) {
            shown = preferredVoice(voices)?.voiceURI || '';
        }
        targetSelectElement.value = shown;
    }

    function preferredVoice(available) {
        return available.find(
            voice => voice.lang === 'en-GB' && voice.name.includes('Google UK English Male')
        ) || available.find(
            voice => voice.lang === 'en-US' && voice.name.includes('Google US English')
        ) || available.find(voice => voice.lang.startsWith('en')) || available[0] || null;
    }

    function checkAndPopulateVoices() {
        if (!('speechSynthesis' in window)) {
            return;
        }

        // Only try to populate if voices are not yet loaded
        if (window.speechSynthesis.getVoices().length === 0) {
            // Some browsers never provide voices; onvoiceschanged still covers late arrivals.
            if (++voiceChecks < MAX_VOICE_CHECKS) setTimeout(checkAndPopulateVoices, 1000);
        } else {
            // If voices are loaded and not yet populated
            if (voices.length === 0) {
                if (modalVoiceSelectPersonalityModal) populateVoiceList(modalVoiceSelectPersonalityModal);
                populateVoiceList(modalVoiceSelectStandalone);
            }
        }
    }

    // Initialize speech synthesis and voice loading
    if ('speechSynthesis' in window) {
        console.log("SpeechSynthesis API detected. Setting up voice loading.");
        speechSynthesis.onvoiceschanged = () => {
            // Re-populate and re-evaluate visibility for both dropdowns when voices change
            if (modalVoiceSelectPersonalityModal) populateVoiceList(modalVoiceSelectPersonalityModal);
            populateVoiceList(modalVoiceSelectStandalone);
        };

        // Initial populate calls
        if (modalVoiceSelectPersonalityModal) populateVoiceList(modalVoiceSelectPersonalityModal);
        populateVoiceList(modalVoiceSelectStandalone);
        checkAndPopulateVoices(); // Start checking if voices load later
    } else {
        console.warn("Web Speech API (SpeechRecognition) not supported in this browser.");
        micButton.style.display = 'none';

        if (modalVoiceSelectPersonalityModal) modalVoiceSelectPersonalityModal.disabled = true;
        if (voiceSelectorContainerPersonalityModal) voiceSelectorContainerPersonalityModal.style.display = 'none';

        modalVoiceSelectStandalone.disabled = true;
        if (voiceSelectorContainerStandalone) voiceSelectorContainerStandalone.style.display = 'none';
    }

    window.addEventListener('pagehide', function () {
        if ('speechSynthesis' in window) {
            window.speechSynthesis.cancel();
        }
    });

    // Initialize Speech Recognition
    if ('SpeechRecognition' in window || 'webkitSpeechRecognition' in window) {
        recognition = new (window.SpeechRecognition || window.webkitSpeechRecognition)();
        recognition.continuous = false;
        recognition.interimResults = true;
        recognition.lang = 'en-GB';

        recognition.onstart = function () {
            micButton.classList.add('listening');
            micButton.title = 'Listening... Click to stop.';
            console.log('Speech recognition started.');
        };

        recognition.onresult = function (event) {
            if (sending || !voiceSessionActive) return;
            let interimTranscript = '';
            let finalTranscript = '';

            for (let i = event.resultIndex; i < event.results.length; ++i) {
                if (event.results[i].isFinal) {
                    finalTranscript += event.results[i][0].transcript;
                } else {
                    interimTranscript += event.results[i][0].transcript;
                }
            }

            userInput.value = finalTranscript || interimTranscript;
            userInput.style.height = 'auto';
            userInput.style.height = (userInput.scrollHeight) + 'px';

            if (finalTranscript.trim()) {
                console.log('Final Speech recognized:', finalTranscript);
                sendMessage(true); // Pass true because input is speech
            }
        };

        recognition.onerror = function (event) {
            console.error('Speech recognition error:', event.error);
            micButton.classList.remove('listening');
            micButton.title = 'Speech input error.';
        };

        recognition.onend = function () {
            micButton.classList.remove('listening');
            micButton.title = 'Speak your message';
            console.log('Speech recognition ended.');
        };

    } else {
        console.warn('Web Speech API (SpeechRecognition) not supported in this browser.');
        micButton.style.display = 'none';
    }

    // --- Modal Functions ---

    function openPersonalityModal() {
        if (!ENABLE_MULTIPLE_PERSONALITIES_JS || !modalPersonalitySelect) {
            console.log("Personality modal not accessible or disabled.");
            return;
        }

        modalPersonalitySelect.value = currentSelectedPersonality;

        populateVoiceList(modalVoiceSelectPersonalityModal);

        personalityModal.classList.add('visible');
        document.body.style.overflow = 'hidden';
        requestAnimationFrame(() => document.querySelector('.modal.visible .modal-close-button')?.focus());
    }

    function closePersonalityModal() {
        personalityModal.classList.remove('visible');
        changePersonalityButton?.focus();
        document.body.style.overflow = '';
    }

    function savePersonalitySelection() {
        const chosen = modalPersonalitySelect && ENABLE_MULTIPLE_PERSONALITIES_JS
            ? modalPersonalitySelect.value : 'brexna';

        // Saving only a voice must not discard the current conversation.
        if (chosen !== currentSelectedPersonality) {
            sessionId = crypto.randomUUID();
            writeSetting('chatSessionId', sessionId);
            chatBox.innerHTML = initialGreetingMarkup;
            currentSelectedPersonality = chosen;
        }
        writeSetting('selectedPersonality', currentSelectedPersonality);

        updatePersonalityDisplay(currentSelectedPersonality);
        closePersonalityModal();
    }

    function openSpeechSettingsModal() {
        populateVoiceList(modalVoiceSelectStandalone); // Ensure voices are populated and visibility updated

        speechSettingsModal.classList.add('visible');
        document.body.style.overflow = 'hidden';
        requestAnimationFrame(() => document.querySelector('.modal.visible .modal-close-button')?.focus());
    }

    function closeSpeechSettingsModal() {
        speechSettingsModal.classList.remove('visible');
        toggleSpeechSettingsButton?.focus();
        document.body.style.overflow = '';
    }

    function saveSpeechSettings() {
        writeSetting('selectedVoiceURI', modalVoiceSelectStandalone.value);
        closeSpeechSettingsModal();
    }

    // --- Event Listeners ---

    document.addEventListener('keydown', event => {
        const modal = document.querySelector('.modal.visible');
        if (!modal) return;
        if (event.key === 'Escape') modal.querySelector('.modal-close-button').click();
        if (event.key === 'Tab') {
            const controls = [...modal.querySelectorAll('button, select, input')].filter(el => !el.disabled && el.getClientRects().length);
            const first = controls[0], last = controls[controls.length - 1];
            if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
            else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
        }
    });

    // Common modal close listeners
    modalCloseButton.addEventListener('click', closePersonalityModal);
    speechModalCloseButton.addEventListener('click', closeSpeechSettingsModal);

    // Save buttons
    savePersonalityButton.addEventListener('click', savePersonalitySelection);
    saveSpeechSettingsButton.addEventListener('click', saveSpeechSettings);

    // Toggle buttons
    if (changePersonalityButton) {
        changePersonalityButton.addEventListener('click', openPersonalityModal);
    }
    if (toggleSpeechSettingsButton) {
        toggleSpeechSettingsButton.addEventListener('click', openSpeechSettingsModal);
    }

    // Click outside modal to close
    personalityModal.addEventListener('click', function (event) {
        if (event.target === personalityModal) {
            closePersonalityModal();
        }
    });
    speechSettingsModal.addEventListener('click', function (event) {
        if (event.target === speechSettingsModal) {
            closeSpeechSettingsModal();
        }
    });

    // Handle initial personality and speech setting loading
    if (!ENABLE_MULTIPLE_PERSONALITIES_JS) {
        writeSetting('selectedPersonality', 'brexna');
        currentSelectedPersonality = 'brexna';

        populateVoiceList(modalVoiceSelectStandalone); // Ensure visibility and population on load

    } else {
        const storedPersonality = readSetting('selectedPersonality');
        // A saved personality that no longer exists would make every message fail.
        if (!storedPersonality || !Object.hasOwn(PERSONALITIES_DATA, storedPersonality)) {
            writeSetting('selectedPersonality', 'brexna');
            currentSelectedPersonality = 'brexna';
            openPersonalityModal(); // Open personality modal if no personality is stored
        } else {
            currentSelectedPersonality = storedPersonality;
            populateVoiceList(modalVoiceSelectPersonalityModal); // Ensure visibility and population on load
        }
        updatePersonalityDisplay(currentSelectedPersonality); // Update display for current personality
    }

    // These event listeners save the voice choice and keep both dropdowns in step.
    if (modalVoiceSelectPersonalityModal) {
        modalVoiceSelectPersonalityModal.addEventListener('change', function () {
            writeSetting('selectedVoiceURI', this.value);
            if (modalVoiceSelectStandalone) {
                modalVoiceSelectStandalone.value = this.value; // Sync value
            }
        });
    }
    modalVoiceSelectStandalone.addEventListener('change', function () {
        writeSetting('selectedVoiceURI', this.value);
        if (modalVoiceSelectPersonalityModal) {
            modalVoiceSelectPersonalityModal.value = this.value; // Sync value
        }
    });

    // --- Core Chat Functionality ---
    sendButton.addEventListener('click', () => sendMessage(false)); // Call with false for typed input
    micButton.addEventListener('click', toggleSpeechInput);
    // Stopping a reply is separate from stopping speech.
    stopGeneratingButton.addEventListener('click', stopGenerating);

    stopSpeakingButton.addEventListener('click', () => {
        voiceSessionActive = false;
        playbackId++;
        if ('speechSynthesis' in window) {
            window.speechSynthesis.cancel();
            stopSpeakingButton.style.display = 'none';
        }
    });

    userInput.addEventListener('keypress', function (event) {
        if (event.key === 'Enter' && !event.shiftKey) {
            event.preventDefault();
            sendMessage(false); // Call with false for typed input
        }
    });

    userInput.addEventListener('input', function () {
        this.style.height = 'auto';
        this.style.height = (this.scrollHeight) + 'px';
        chatBox.scrollTop = chatBox.scrollHeight;
    });

    // Links in replies open separately, because leaving the page would lose the chat.
    window.DOMPurify?.addHook('afterSanitizeAttributes', node => {
        if (node.tagName === 'A' && node.hasAttribute('href')) {
            node.setAttribute('target', '_blank');
            node.setAttribute('rel', 'noopener noreferrer');
        }
    });

    function renderMarkdown(element, text) {
        if (window.marked && window.DOMPurify) {
            // Replies may not restyle the page or add forms that submit elsewhere.
            element.innerHTML = DOMPurify.sanitize(marked.parse(text),
                { FORBID_TAGS: ['style', 'form'], FORBID_ATTR: ['style'] });
        } else {
            element.textContent = text;
        }
    }

    function addMessage(type, content) {
        const messageDiv = document.createElement('div');
        messageDiv.classList.add('message', `${type}-message`);

        const avatarDiv = document.createElement('div');
        avatarDiv.classList.add('avatar', `${type}-avatar`);
        avatarDiv.textContent = (type === 'user') ? 'You' : 'AI';

        const contentDiv = document.createElement('div');
        contentDiv.classList.add('message-content');

        if (type === 'user') {
            contentDiv.textContent = content;
        } else {
            renderMarkdown(contentDiv, content);
        }

        if (type === 'user') {
            messageDiv.appendChild(contentDiv);
            messageDiv.appendChild(avatarDiv);
        } else {
            messageDiv.appendChild(avatarDiv);
            messageDiv.appendChild(contentDiv);
        }
        chatBox.appendChild(messageDiv);
        chatBox.scrollTop = chatBox.scrollHeight;
        return contentDiv;
    }

    function typeMessage(element, text) {
        renderMarkdown(element, text);
        if (window.Prism) Prism.highlightAllUnder(element);
        const codeBlocks = element.querySelectorAll('pre');
        codeBlocks.forEach(preBlock => {
            const codeElement = preBlock.querySelector('code');
            if (codeElement && !preBlock.querySelector('.copy-button')) {
                const copyButton = document.createElement('button');
                copyButton.classList.add('copy-button');
                copyButton.textContent = 'Copy';
                copyButton.title = 'Copy code to clipboard';
                const codeToCopy = codeElement.textContent;

                copyButton.addEventListener('click', () => {
                    navigator.clipboard.writeText(codeToCopy).then(() => {
                        copyButton.textContent = 'Copied!';
                        copyButton.classList.add('copied');
                        setTimeout(() => {
                            copyButton.textContent = 'Copy';
                            copyButton.classList.remove('copied');
                        }, 2000);
                    }).catch(err => {
                        console.error('Failed to copy code: ', err);
                        copyButton.textContent = 'Error!';
                        copyButton.classList.add('error');
                        setTimeout(() => {
                            copyButton.textContent = 'Copy';
                            copyButton.classList.remove('error');
                        }, 2000);
                    });
                });
                preBlock.appendChild(copyButton);
            }
        });
    }

    function speakMessage(text, resumeListening = true) {
        const currentPlaybackId = ++playbackId;
        return new Promise(resolve => {
            if (!('speechSynthesis' in window)) {
                resolve();
                return;
            }

            window.speechSynthesis.cancel();
            stopSpeakingButton.style.display = 'flex';

            let cleanedText = text;
            // Code blocks go first so their contents cannot confuse the other rules.
            cleanedText = cleanedText.replace(/```[\s\S]*?```/g, '');
            cleanedText = cleanedText.replace(/^(\*|\-|\+) /gm, '');
            cleanedText = cleanedText.replace(/(\*\*|\*)([^\s].*?)\1/g, '$2');
            // Underscores inside words, as in file_name_here, are not emphasis.
            cleanedText = cleanedText.replace(/(?<![A-Za-z0-9])(__|_)(?=\S)(.*?\S)\1(?![A-Za-z0-9])/g, '$2');
            cleanedText = cleanedText.replace(/`([^`]+?)`/g, '$1');
            cleanedText = cleanedText.replace(/^(#+)\s*/gm, '');
            cleanedText = cleanedText.replace(/\n\n+/g, '. ');
            cleanedText = cleanedText.replace(/\n/g, ' ');
            cleanedText = cleanedText.replace(/\s+/g, ' ').trim();

            const words = cleanedText.split(' ');
            // A reply made only of code leaves nothing to say.
            const numChunks = cleanedText ? Math.ceil(words.length / MAX_SPEECH_CHUNK_LENGTH) : 0;
            let currentChunkIndex = 0;

            const speakNextChunk = () => {
                if (currentChunkIndex < numChunks) {
                    const start = currentChunkIndex * MAX_SPEECH_CHUNK_LENGTH;
                    const end = Math.min((currentChunkIndex + 1) * MAX_SPEECH_CHUNK_LENGTH, words.length);
                    const chunk = words.slice(start, end).join(' ');

                    const utterance = new SpeechSynthesisUtterance(chunk);

                    const currentVoices = window.speechSynthesis.getVoices();
                    let storedVoiceURI = null;
                    try { storedVoiceURI = localStorage.getItem('selectedVoiceURI'); } catch { /* Storage blocked. */ }
                    let voiceToUse = null;

                    if (storedVoiceURI) {
                        voiceToUse = currentVoices.find(v => v.voiceURI === storedVoiceURI);
                    }

                    let activeVoiceSelect = ENABLE_MULTIPLE_PERSONALITIES_JS
                        ? (modalVoiceSelectPersonalityModal)
                        : (modalVoiceSelectStandalone);

                    const useBrowserDefault = storedVoiceURI === '';

                    if (!useBrowserDefault && !voiceToUse && activeVoiceSelect && activeVoiceSelect.value) {
                        voiceToUse = currentVoices.find(v => v.voiceURI === activeVoiceSelect.value);
                    }

                    if (!useBrowserDefault && !voiceToUse && currentVoices.length > 0) {
                        voiceToUse = currentVoices.find(
                            voice => voice.lang === 'en-GB' && voice.name.includes('Google UK English Male')
                        ) || currentVoices.find(
                            voice => voice.lang === 'en-US' && voice.name.includes('Google US English')
                        ) || currentVoices.find(voice => voice.lang.startsWith('en')) || currentVoices[0];
                    }

                    if (voiceToUse) {
                        utterance.voice = voiceToUse;
                        utterance.lang = voiceToUse.lang;
                    }

                    utterance.rate = 1.12;
                    utterance.pitch = 1.0;

                    utterance.onend = () => {
                        if (currentPlaybackId !== playbackId) { resolve(); return; }
                        currentChunkIndex++;
                        if (currentChunkIndex < numChunks) {
                            speakNextChunk();
                        } else {
                            stopSpeakingButton.style.display = 'none';
                            resolve();
                            // Auto-enable speech-to-text after AI finishes speaking
                            finishSpeechReply(resumeListening);
                        }
                    };

                    utterance.onerror = (event) => {
                        if (currentPlaybackId !== playbackId) { resolve(); return; }
                        console.error('Speech synthesis error:', event.error);
                        stopSpeakingButton.style.display = 'none';
                        if (!resumeListening) finishSpeechReply(false);
                        resolve();
                    };

                    window.speechSynthesis.speak(utterance);
                } else {
                    stopSpeakingButton.style.display = 'none';
                    resolve();
                    // Auto-enable speech-to-text after AI finishes speaking
                    finishSpeechReply(resumeListening);
                }
            };
            speakNextChunk();
        });
    }

    function finishSpeechReply(resumeListening) {
        if (resumeListening && voiceSessionActive) {
            if (recognition && !micButton.classList.contains('listening')) startListening();
        } else {
            voiceSessionActive = false;
            if (recognition) recognition.stop();
            micButton.classList.remove('listening');
            micButton.title = 'Speak your message';
        }
    }

    // start() throws if recognition is already starting or running.
    function startListening() {
        try {
            recognition.start();
        } catch (error) {
            console.warn('Speech recognition could not start:', error);
        }
    }

    function isGoodbye(message) {
        return /\b(?:good[\s-]*bye|bye(?:[\s-]*bye)?)\b/i.test(message);
    }

    function removeInitialGreeting() {
        document.getElementById('initial-greeting')?.remove();
    }

    function toggleSpeechInput() {
        if (!recognition) return;
        playbackId++;
        if ('speechSynthesis' in window) {
            window.speechSynthesis.cancel();
            stopSpeakingButton.style.display = 'none';
        }
        if (micButton.classList.contains('listening')) {
            voiceSessionActive = false;
            recognition.stop();
        } else {
            voiceSessionActive = true;
            userInput.value = '';
            startListening();
        }
    }

    // Server-Sent Events over fetch, because the request needs a POST body.
    async function readEvents(response, onEvent) {
        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        let buffer = '';
        for (;;) {
            const { value, done } = await reader.read();
            buffer += decoder.decode(value, { stream: !done });
            const blocks = buffer.split('\n\n');
            buffer = blocks.pop();
            for (const block of blocks) {
                const lines = block.split('\n');
                const type = lines.find(line => line.startsWith('event: '));
                const data = lines.find(line => line.startsWith('data: '));
                if (type && data) onEvent(type.slice(7), JSON.parse(data.slice(6)));
            }
            if (done) return;
        }
    }

    // Renders partial replies at most every 80ms. Markdown treats an unfinished code fence as code.
    function createReply() {
        let element = null;
        let text = '';
        let timer = null;
        const render = () => {
            clearTimeout(timer);
            timer = null;
            const follow = chatBox.scrollHeight - chatBox.scrollTop - chatBox.clientHeight < 120;
            if (!element) element = addMessage('bot', '');
            typeMessage(element, text);
            // Instant, so a half-finished smooth scroll cannot stop the reply being followed.
            if (follow) chatBox.scrollTo({ top: chatBox.scrollHeight, behavior: 'instant' });
        };
        return {
            append(delta) {
                const first = !text;
                text += delta;
                if (first) render();
                else if (!timer) timer = setTimeout(render, 80);
            },
            finish(finalText) {
                text = finalText;
                render();
            },
            interrupt(note) {
                if (text) render();
                else element = addMessage('bot', '');
                const notice = document.createElement('p');
                notice.className = 'reply-note';
                notice.textContent = note;
                element.appendChild(notice);
                chatBox.scrollTop = chatBox.scrollHeight;
            }
        };
    }

    async function stopGenerating() {
        const active = activeRequest;
        if (!active || active.stopping) return;
        active.stopping = true;
        stopGeneratingButton.disabled = true;
        try {
            const response = await fetch('/chat/cancel', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ requestId: active.id })
            });
            // A started request that can no longer be cancelled has already been saved.
            if (response.status === 404 && active.started) return;
        } catch (error) {
            console.warn('Could not send the cancellation:', error);
        }
        active.stopped = true;
        active.controller.abort();
    }

    async function sendMessage(isSpeechInput = false) { // Added isSpeechInput parameter
        const message = userInput.value.trim();
        const selectedPersonality = currentSelectedPersonality;
        const userTimezone = Intl.DateTimeFormat().resolvedOptions().timeZone;

        if (message === '' || sending) return;
        // Latch the end of the voice session before any asynchronous reply callbacks.
        if (isSpeechInput && isGoodbye(message)) voiceSessionActive = false;
        sending = true;
        sendButton.disabled = true;
        sendButton.hidden = true;
        stopGeneratingButton.hidden = false;
        stopGeneratingButton.disabled = false;
        if (changePersonalityButton) changePersonalityButton.disabled = true;
        const selection = providers.selection();
        const providerName = providers.name();
        providers.setBusy(true);

        removeInitialGreeting();

        addMessage('user', message);
        userInput.value = '';
        userInput.style.height = 'auto';
        chatBox.scrollTop = chatBox.scrollHeight;

        typingIndicator.classList.add('visible');
        const active = { id: crypto.randomUUID(), controller: new AbortController() };
        activeRequest = active;
        // Allows for the server's own timeout, including one retry of a failed session resume.
        const timeout = setTimeout(() => active.controller.abort(), (providers.timeout() * 2 + 40) * 1000);
        const waitingNotice = document.createElement('span');
        waitingNotice.className = 'waiting-notice';
        waitingNotice.textContent = 'A.I. is thinking...';
        waitingNotice.setAttribute('role', 'status');
        typingIndicator.appendChild(waitingNotice);
        const slowNotice = setTimeout(() => {
            waitingNotice.textContent = `${providerName} is taking longer than usual…`;
        }, 15000);
        const reply = createReply();
        let partial = false;

        try {
            const response = await fetch('/chat/stream', {
                method: 'POST',
                signal: active.controller.signal,
                headers: {
                    'Content-Type': 'application/json'
                },
                body: JSON.stringify({
                    message: message,
                    personality: selectedPersonality,
                    timezone: userTimezone,
                    sessionId: sessionId,
                    requestId: active.id,
                    ...selection
                })
            });

            if (!response.ok) {
                const data = await response.json().catch(() => ({}));
                throw new Error(data.error || `The server returned status ${response.status}.`);
            }
            let answer = null;
            let failure = null;
            await readEvents(response, (type, data) => {
                if (type === 'start') {
                    active.started = true;
                } else if (type === 'delta') {
                    partial = true;
                    typingIndicator.classList.remove('visible');
                    reply.append(data.text);
                } else if (type === 'done') {
                    answer = data.response;
                } else if (type === 'error') {
                    // The stream can report a Stop before the cancel request has returned.
                    if (data.code === 'cancelled' && active.stopping) active.stopped = true;
                    failure = data.error;
                }
            });
            if (failure) throw new Error(failure);
            if (typeof answer !== 'string' || !answer.trim()) {
                throw new Error('The reply was interrupted before it finished.');
            }
            reply.finish(answer);
            // A successful reply can clear an earlier sign-in warning.
            providers.refresh();
            // Speech starts only once the reply is complete, and must not keep the chat locked.
            if (isSpeechInput && ('speechSynthesis' in window)) {
                speakMessage(answer, !isGoodbye(message)).catch(error => console.error('Speech playback failed:', error));
            }
        } catch (error) {
            if (active.stopped) {
                reply.interrupt('Reply stopped. This exchange was not saved.');
            } else {
                console.error('Chat request failed:', error);
                if (partial) reply.interrupt('Reply interrupted. This exchange was not saved.');
                addMessage('bot', error.name === 'AbortError'
                    ? 'Error: The request took too long. Please try again.'
                    : `Error: ${error.message || error}`);
                providers.refresh();
            }
            if (!userInput.value) {
                userInput.value = message;
                userInput.style.height = 'auto';
                userInput.style.height = (userInput.scrollHeight) + 'px';
            }
            chatBox.scrollTop = chatBox.scrollHeight;
        } finally {
            clearTimeout(timeout);
            clearTimeout(slowNotice);
            waitingNotice.remove();
            typingIndicator.classList.remove('visible');
            activeRequest = null;
            sending = false;
            sendButton.disabled = false;
            sendButton.hidden = false;
            stopGeneratingButton.hidden = true;
            providers.setBusy(false);
            if (changePersonalityButton) changePersonalityButton.disabled = false;
        }
    }
});
