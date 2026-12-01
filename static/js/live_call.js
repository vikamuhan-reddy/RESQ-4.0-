/**
 * RESQ live voice call in the browser.
 * Input device (microphone, or a virtual cable carrying a phone call) -> 16 kHz 16-bit PCM -> WebSocket.
 * The agent's 24 kHz PCM comes back and plays on the chosen output (a speaker, or the cable into the phone call).
 */
const PCM_WORKLET = `
class Pcm16 extends AudioWorkletProcessor {
  constructor() { super(); this.buf = new Int16Array(1600); this.n = 0; }
  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (ch) for (let i = 0; i < ch.length; i++) {
      const s = Math.max(-1, Math.min(1, ch[i]));
      this.buf[this.n++] = s < 0 ? s * 0x8000 : s * 0x7fff;
      if (this.n === this.buf.length) { this.port.postMessage(this.buf.buffer.slice(0)); this.n = 0; }  // every 100 ms
    }
    return true;
  }
}
registerProcessor('pcm16', Pcm16);`;

class LiveCallClient {
    constructor({ url, inputId = '', outputId = '', monitorId = '', bridge = false, onEvent = () => {}, onLevel = () => {} }) {
        Object.assign(this, { url, inputId, outputId, monitorId, bridge, onEvent, onLevel });
        this.sources = [];
        this.next = new Map();
    }

    /** Lists audio devices; asks for microphone permission first so the names are visible. */
    static async devices() {
        try {
            const s = await navigator.mediaDevices.getUserMedia({ audio: true });
            s.getTracks().forEach(t => t.stop());
        } catch (e) { /* names stay hidden without permission */ }
        const all = await navigator.mediaDevices.enumerateDevices();
        return { inputs: all.filter(d => d.kind === 'audioinput'), outputs: all.filter(d => d.kind === 'audiooutput') };
    }

    static async testTone(outputId) {
        const ctx = new AudioContext();
        if (outputId && ctx.setSinkId) await ctx.setSinkId(outputId);
        const osc = ctx.createOscillator();
        osc.frequency.value = 660;
        osc.connect(ctx.destination);
        osc.start();
        osc.stop(ctx.currentTime + 0.6);
        setTimeout(() => ctx.close(), 1000);
    }

    async start() {
        if (!window.isSecureContext) throw new Error('Microphone needs https or localhost');
        // A virtual cable carries clean call audio: echo cancellation and noise suppression would only damage it
        this.stream = await navigator.mediaDevices.getUserMedia({ audio: {
            deviceId: this.inputId ? { exact: this.inputId } : undefined, channelCount: 1,
            echoCancellation: !this.bridge, noiseSuppression: !this.bridge, autoGainControl: !this.bridge,
        } });
        this.inCtx = new AudioContext({ sampleRate: 16000 });
        const moduleUrl = URL.createObjectURL(new Blob([PCM_WORKLET], { type: 'application/javascript' }));
        await this.inCtx.audioWorklet.addModule(moduleUrl);
        const source = this.inCtx.createMediaStreamSource(this.stream);
        this.node = new AudioWorkletNode(this.inCtx, 'pcm16');
        const silent = this.inCtx.createGain();
        silent.gain.value = 0;
        source.connect(this.node).connect(silent).connect(this.inCtx.destination);  // keeps the worklet running
        this.node.port.onmessage = (e) => {
            if (this.ws && this.ws.readyState === 1) this.ws.send(e.data);
            const pcm = new Int16Array(e.data);
            let peak = 0;
            for (let i = 0; i < pcm.length; i += 8) peak = Math.max(peak, Math.abs(pcm[i]));
            this.onLevel(peak / 32768);
        };

        this.outCtx = new AudioContext({ sampleRate: 24000 });
        if (this.outputId && this.outCtx.setSinkId) await this.outCtx.setSinkId(this.outputId);
        if (this.monitorId) {
            // Let the team hear both sides without feeding anything back into the call
            this.monCtx = new AudioContext({ sampleRate: 24000 });
            if (this.monCtx.setSinkId) await this.monCtx.setSinkId(this.monitorId);
            this.monitorEl = new Audio();
            this.monitorEl.srcObject = this.stream;
            if (this.monitorEl.setSinkId) await this.monitorEl.setSinkId(this.monitorId);
            this.monitorEl.play().catch(() => {});
        }

        this.ws = new WebSocket(this.url);
        this.ws.binaryType = 'arraybuffer';
        this.ws.onmessage = (e) => {
            if (e.data instanceof ArrayBuffer) return this.play(e.data);
            let msg;
            try { msg = JSON.parse(e.data); } catch (err) { return; }
            if (msg.type === 'interrupted') this.flush();
            this.onEvent(msg);
        };
        this.ws.onclose = () => this.onEvent({ type: 'closed' });
        this.ws.onerror = () => this.onEvent({ type: 'error', message: 'Connection to RESQ lost' });
    }

    play(buffer) {
        const pcm = new Int16Array(buffer);
        const f32 = new Float32Array(pcm.length);
        for (let i = 0; i < pcm.length; i++) f32[i] = pcm[i] / 0x8000;
        for (const ctx of [this.outCtx, this.monCtx]) {
            if (!ctx) continue;
            const ab = ctx.createBuffer(1, f32.length, 24000);
            ab.copyToChannel(f32, 0);
            const src = ctx.createBufferSource();
            src.buffer = ab;
            src.connect(ctx.destination);
            const at = Math.max(ctx.currentTime + 0.04, this.next.get(ctx) || 0);
            src.start(at);
            this.next.set(ctx, at + ab.duration);
            this.sources.push(src);
            src.onended = () => { this.sources = this.sources.filter(s => s !== src); };
        }
    }

    /** The caller started talking over the agent: stop what is still queued. */
    flush() {
        this.sources.forEach(s => { try { s.stop(); } catch (e) {} });
        this.sources = [];
        this.next.clear();
    }

    say(text) {
        if (this.ws && this.ws.readyState === 1) this.ws.send(JSON.stringify({ type: 'say', text }));
    }

    async stop() {
        try { if (this.ws && this.ws.readyState === 1) this.ws.send(JSON.stringify({ type: 'stop' })); } catch (e) {}
        try { this.ws && this.ws.close(); } catch (e) {}
        this.flush();
        if (this.stream) this.stream.getTracks().forEach(t => t.stop());
        if (this.monitorEl) this.monitorEl.pause();
        for (const ctx of [this.inCtx, this.outCtx, this.monCtx]) {
            if (ctx && ctx.state !== 'closed') await ctx.close().catch(() => {});
        }
    }
}
