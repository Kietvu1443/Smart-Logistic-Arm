let timer = null;
let config = null;

async function beat() {
    if (!config) return;
    try {
        const response = await fetch('/api/control/poll', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'X-HMI-Token': config.token,
                'X-HMI-Client': config.client,
            },
            body: '{}',
            signal: AbortSignal.timeout(650),
        });
        const payload = await response.json();
        if (!response.ok) {
            postMessage({type: 'error', error: payload.error || 'Poll rejected'});
        } else {
            postMessage({type: 'status', status: payload});
        }
    } catch (error) {
        postMessage({type: 'error', error: error?.message || 'Poll failed'});
    }
}

onmessage = event => {
    const data = event.data || {};
    if (data.type === 'start') {
        config = {token: data.token, client: data.client};
        if (timer !== null) clearInterval(timer);
        timer = setInterval(beat, 250);
        beat();
    } else if (data.type === 'stop') {
        if (timer !== null) clearInterval(timer);
        timer = null;
        config = null;
    }
};
