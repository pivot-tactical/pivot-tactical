import { render, screen, cleanup, act, fireEvent } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest';
import { InstructorConsole } from './InstructorConsole';
import { api } from '../api';
import { PivotSocket } from '../ws';
import { AudioIO } from '../audio';
import { ApiError } from '../errors';

// A fully-formed EventRow for the running log, overridable per test.
function makeEvent(overrides: Record<string, unknown> = {}) {
  return {
    event_id: 'evt-1',
    trainee_name: 'ALPHA',
    frequency: '14.250 MHz',
    band_region: 'HF',
    tx_mode: 'Plain',
    audibility: 'Heard',
    sync_status: 'Completed',
    jammed: false,
    snr_db: 20,
    timestamp_start: '2026-06-05T12:00:00+00:00',
    duration_ms: 1500,
    transcription: 'helo wrld',
    transcription_confidence: 0.4,
    transcription_status: 'Done',
    transcription_original: null,
    transcription_edited: false,
    ...overrides,
  };
}

// A stable external-store snapshot mirrors AudioIO's readiness subscription.
vi.mock('../audio', () => ({
  AudioIO: vi.fn().mockImplementation(function () {
    let state = { status: 'ready', error: null, deviceId: '' };
    const listeners = new Set<Function>();
    return {
      getMicState: () => state,
      onMicState: (listener: Function) => { listeners.add(listener); return () => listeners.delete(listener); },
      setMicState: (next: typeof state) => { state = next; listeners.forEach((listener) => listener(state)); },
      getInputLevel: vi.fn(() => 0),
      setInputDevice: vi.fn().mockResolvedValue(undefined),
      init: vi.fn().mockResolvedValue(undefined),
      prewarm: vi.fn().mockResolvedValue(undefined),
      startCapture: vi.fn().mockResolvedValue(undefined),
      stopCapture: vi.fn(),
      setVolume: vi.fn(),
      play: vi.fn(),
      close: vi.fn(),
    };
  }),
  loadVolume: vi.fn(() => 1),
  saveVolume: vi.fn(),
  parseTaggedAudio: vi.fn(),
  pcmLevel: vi.fn(),
  playClick: vi.fn(),
  playSyncTone: vi.fn(),
}));

// Mock api
vi.mock('../api', () => ({
  api: {
    status: vi.fn().mockResolvedValue({}),
    getUpdates: vi.fn().mockResolvedValue([]),
    checkUpdates: vi.fn().mockResolvedValue({ standing: 'current' }),
    getSettings: vi.fn().mockResolvedValue({}),
    instructorRadios: vi.fn().mockResolvedValue([]),
    recentEvents: vi.fn().mockResolvedValue([]),
    sessions: vi.fn().mockResolvedValue([]),
    events: vi.fn().mockResolvedValue([]),
    exportSession: vi.fn().mockResolvedValue(undefined),
    getConfig: vi.fn().mockResolvedValue({}),
    updateSettings: vi.fn().mockResolvedValue({ applied: {} }),
    scenario: vi.fn().mockResolvedValue({}),
    bandProfile: vi.fn().mockResolvedValue({ crypto_enabled: true }),
    terminals: vi.fn().mockResolvedValue({ session_active: false, terminals: [] }),
    refreshUpdates: vi.fn().mockResolvedValue({ standing: 'current' }),
    recordingsLocation: vi.fn().mockResolvedValue({ path: '/data/recordings', exists: true }),
    openRecordingsFolder: vi.fn().mockResolvedValue({ opened: true, path: '/data/recordings' }),
    editTranscription: vi.fn(),
    eventAudioUrl: vi.fn().mockReturnValue('blob:audio'),
    importUpdate: vi.fn(),
    applyUpdate: vi.fn().mockResolvedValue({ staged: true, tag: '', restart_required: true }),
    rollbackUpdate: vi.fn().mockResolvedValue({ staged: true, tag: '', rollback: true, restart_required: true }),
    retainedVersions: vi.fn().mockResolvedValue({ retained: [], current_version: '1.0.0' }),
    restartServer: vi.fn().mockResolvedValue({}),
    startSession: vi.fn().mockResolvedValue({ id: 'sess-1' }),
    endSession: vi.fn().mockResolvedValue({}),
    addInstructorRadio: vi.fn().mockResolvedValue({}),
    removeInstructorRadio: vi.fn().mockResolvedValue({}),
  },
  getToken: vi.fn().mockReturnValue('mock-token'),
}));

// Emulate the authenticated handshake before loading console data.
vi.mock('../ws', () => ({
  PivotSocket: vi.fn().mockImplementation(function () {
    const handlers = new Map<string, Set<Function>>();
    const socket = {
      connected: false,
      on: vi.fn((event: string, handler: Function) => {
        if (!handlers.has(event)) handlers.set(event, new Set());
        handlers.get(event)!.add(handler);
        return () => handlers.get(event)?.delete(handler);
      }),
      onAudio: vi.fn(),
      connect: vi.fn(() => {
        socket.connected = true;
        queueMicrotask(() => socket.emit('welcome', { role: 'instructor' }));
      }),
      disconnect: vi.fn(() => { socket.connected = false; }),
      send: vi.fn(),
      sendAudio: vi.fn(),
      instrPttStart: vi.fn(),
      instrPttEnd: vi.fn(),
      instrPttAbort: vi.fn(),
      instrTune: vi.fn(),
      instrMode: vi.fn(),
      instrRxNoise: vi.fn(),
      emit: (event: string, payload: unknown) => {
        if (event === 'close') socket.connected = false;
        if (event === 'open' || event === 'welcome') socket.connected = true;
        handlers.get(event)?.forEach((handler) => handler(payload));
      },
    };
    return socket;
  }),
}));

beforeEach(() => {
  localStorage.clear();
  vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => {});
  vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue(undefined);
  vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => {});
});

// Avoid offsetHeight/Width issues in jsdom by mocking
Object.defineProperty(HTMLElement.prototype, 'offsetHeight', { configurable: true, value: 100 });
Object.defineProperty(HTMLElement.prototype, 'offsetWidth', { configurable: true, value: 100 });

describe('InstructorConsole', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  afterEach(() => {
    cleanup();
  });

  it('renders settings tab when mustChangePassword is true', async () => {
    await act(async () => {
      render(<InstructorConsole timezone="UTC" mustChangePassword={true} onTimezone={vi.fn()} onLogout={vi.fn()} />);
    });

    expect(screen.getByText('Instructor Password')).toBeInTheDocument();
    expect(screen.getByText('You are using the default password. Please change it.')).toBeInTheDocument();
  });

  it('renders radios tab by default when mustChangePassword is false', async () => {
    await act(async () => {
      render(<InstructorConsole timezone="UTC" mustChangePassword={false} onTimezone={vi.fn()} onLogout={vi.fn()} />);
    });

    expect(screen.getByText('Running Event Log')).toBeInTheDocument();
  });

  it('can switch between tabs', async () => {
    await act(async () => {
      render(<InstructorConsole timezone="UTC" mustChangePassword={false} onTimezone={vi.fn()} onLogout={vi.fn()} />);
    });

    const monitorTabBtn = screen.getByRole('tab', { name: /monitor/i });

    await act(async () => {
      fireEvent.click(monitorTabBtn);
    });

    expect(screen.getByText(/Connected Terminals/i)).toBeInTheDocument();

    const settingsTabBtn = screen.getByRole('tab', { name: /settings/i });

    await act(async () => {
      fireEvent.click(settingsTabBtn);
    });

    expect(screen.getByText('Instructor Password')).toBeInTheDocument();
  });

  it('single-click on a transcript opens a freeform edit box and saves the correction', async () => {
    (api.recentEvents as any).mockResolvedValueOnce([makeEvent()]);
    (api.editTranscription as any).mockResolvedValueOnce(
      makeEvent({ transcription: 'hello world', transcription_original: 'helo wrld', transcription_edited: true })
    );

    await act(async () => {
      render(<InstructorConsole timezone="UTC" mustChangePassword={false} onTimezone={vi.fn()} onLogout={vi.fn()} />);
    });

    // Single click turns the transcript into an editable box.
    const cell = await screen.findByText('helo wrld');
    await act(async () => { fireEvent.click(cell); });
    const box = screen.getByLabelText('Edit transcript') as HTMLTextAreaElement;
    expect(box).toBeInTheDocument();

    await act(async () => {
      fireEvent.change(box, { target: { value: 'hello world' } });
      fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    });

    expect(api.editTranscription).toHaveBeenCalledWith('evt-1', 'hello world');
  });

  it('Escape cancels an edit without calling the API', async () => {
    (api.recentEvents as any).mockResolvedValueOnce([makeEvent()]);

    await act(async () => {
      render(<InstructorConsole timezone="UTC" mustChangePassword={false} onTimezone={vi.fn()} onLogout={vi.fn()} />);
    });

    const cell = await screen.findByText('helo wrld');
    await act(async () => { fireEvent.click(cell); });
    const box = screen.getByLabelText('Edit transcript');
    await act(async () => {
      fireEvent.change(box, { target: { value: 'something else' } });
      fireEvent.keyDown(box, { key: 'Escape' });
    });

    expect(api.editTranscription).not.toHaveBeenCalled();
    expect(screen.getByText('helo wrld')).toBeInTheDocument();
  });

  it('an already-edited transcript highlights changes (char-level for fixes, whole word for rewords) with an edited badge', async () => {
    // "grid 123456 to cat" -> "grid 123556 to dog":
    //  - a single-digit fix (123456 -> 123556) should highlight only the digit,
    //    NOT the whole number token;
    //  - an unrelated reword (cat -> dog) should highlight the whole word;
    //  - unchanged words (grid, to) should not be highlighted at all.
    (api.recentEvents as any).mockResolvedValueOnce([
      makeEvent({
        transcription: 'grid 123556 to dog',
        transcription_original: 'grid 123456 to cat',
        transcription_edited: true,
      }),
    ]);

    let container: HTMLElement;
    await act(async () => {
      const r = render(<InstructorConsole timezone="UTC" mustChangePassword={false} onTimezone={vi.fn()} onLogout={vi.fn()} />);
      container = r.container;
    });

    // The "edited" badge is shown, and the full corrected text is rendered.
    expect(await screen.findByText(/edited/)).toBeInTheDocument();
    const cell = container!.querySelector('.transcript') as HTMLElement;
    expect(cell.textContent).toContain('grid 123556 to dog');

    // The badge trails the text (right side) so edited rows stay left-aligned.
    const badge = cell.querySelector('.transcript__badge')!;
    expect(cell.lastElementChild).toBe(badge);

    const marks = Array.from(container!.querySelectorAll('.transcript__edit')).map((m) => m.textContent);
    const highlighted = marks.join('|');
    // Character-level: the changed digit is marked, but not the whole number.
    expect(highlighted).toContain('5');
    expect(marks).not.toContain('123556');
    const digitMark = Array.from(container!.querySelectorAll('.transcript__edit')).find((m) => m.textContent === '5')!;
    expect(digitMark.previousSibling?.textContent).toBe('123');
    expect(digitMark.nextSibling?.textContent).toBe('56');
    // Whole-word: the reworded token is marked in full.
    expect(marks).toContain('dog');
    // Unchanged words are never highlighted.
    expect(highlighted).not.toContain('grid');
    expect(marks).not.toContain('to');
  });

  it('refines single-character suffix fixes down to character level while marking wholesale rewords as full words', async () => {
    (api.recentEvents as any).mockResolvedValueOnce([
      makeEvent({
        transcription: 'walking fast to store',
        transcription_original: 'walked slow to store',
        transcription_edited: true,
      }),
    ]);

    let container: HTMLElement;
    await act(async () => {
      const r = render(<InstructorConsole timezone="UTC" mustChangePassword={false} onTimezone={vi.fn()} onLogout={vi.fn()} />);
      container = r.container;
    });

    await screen.findByText(/edited/);
    const marks = Array.from(container!.querySelectorAll('.transcript__edit')).map((m) => m.textContent);
    // Suffix fix 'walked' -> 'walking': 'ing' is highlighted as character-level edit
    expect(marks).toContain('ing');
    expect(marks).not.toContain('walking');
    // Wholesale reword 'slow' -> 'fast': whole word 'fast' is highlighted
    expect(marks).toContain('fast');
  });

  it('refines short base word suffix fixes (e.g. go -> going) down to character level', async () => {
    (api.recentEvents as any).mockResolvedValueOnce([
      makeEvent({
        transcription: 'going fast to store',
        transcription_original: 'go slow to store',
        transcription_edited: true,
      }),
    ]);

    let container: HTMLElement;
    await act(async () => {
      const r = render(<InstructorConsole timezone="UTC" mustChangePassword={false} onTimezone={vi.fn()} onLogout={vi.fn()} />);
      container = r.container;
    });

    await screen.findByText(/edited/);
    const marks = Array.from(container!.querySelectorAll('.transcript__edit')).map((m) => m.textContent);
    // Suffix fix 'go' -> 'going': 'ing' is highlighted as character-level edit, not 'going' as a whole
    expect(marks).toContain('ing');
    expect(marks).not.toContain('going');
  });

  it('positively confirms a deliberately chosen version, distinct from the auto-staged one', async () => {
    const release = (tag: string) => ({
      tag, name: tag, prerelease: false, standing: 'newer', published_at: '',
      has_asset: true, asset_url: `u-${tag}`, sha256_url: `s-${tag}`,
      sig_url: `g-${tag}`, asset_name: `a-${tag}`,
    });
    // Auto-update staged 2.0.0; the instructor wants 1.5.0 instead.
    vi.mocked(api.checkUpdates).mockResolvedValue({
      current_version: '1.0.0', channel: 'stable', auto_update: true, updater: 'staged',
      reachable: true, error: null, last_checked: new Date().toISOString(), checking: false,
      available: [release('2.0.0'), release('1.5.0')], releases: [], staged_tag: '2.0.0',
    } as any);
    vi.mocked(api.applyUpdate).mockResolvedValue(
      { staged: true, tag: '1.5.0', restart_required: true } as any);

    await act(async () => {
      render(<InstructorConsole timezone="UTC" mustChangePassword={false} onTimezone={vi.fn()} onLogout={vi.fn()} />);
    });
    await act(async () => {
      fireEvent.click(screen.getByRole('tab', { name: /settings/i }));
    });

    // The auto-staged version is reported first.
    expect(await screen.findByText(/2\.0\.0 ready — restart PIVOT to apply/)).toBeInTheDocument();

    // Open the version list and install a different one.
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: /choose a different version/i }));
    });
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: /download & install/i }));
    });

    // The headline now positively confirms the instructor's pick — not 2.0.0.
    expect(await screen.findByText(/Version 1\.5\.0 selected and staged/)).toBeInTheDocument();
    expect(screen.queryByText(/2\.0\.0 ready — restart PIVOT to apply/)).not.toBeInTheDocument();
    expect(api.applyUpdate).toHaveBeenCalledWith('1.5.0', 'u-1.5.0', 's-1.5.0', 'g-1.5.0', 'a-1.5.0');
  });

  it('imports an update package with its signature, and needs both files', async () => {
    vi.mocked(api.importUpdate).mockResolvedValue(
      { staged: true, tag: 'v0.9.0', older: true, restart_required: true });
    await act(async () => {
      render(<InstructorConsole timezone="UTC" mustChangePassword={false} onTimezone={vi.fn()} onLogout={vi.fn()} />);
    });
    await act(async () => {
      fireEvent.click(screen.getByRole('tab', { name: /settings/i }));
    });
    const input = screen.getByLabelText('Update package and signature');
    const pkg = new File(['zip'], 'PIVOT-Tactical-win64.zip');
    const sig = new File(['c2ln\n'], 'PIVOT-Tactical-win64.zip.mldsa.sig');
    sig.text = async () => 'c2ln\n';

    await act(async () => { fireEvent.change(input, { target: { files: [pkg] } }); });
    expect(screen.getByText(/Select two files together/)).toBeInTheDocument();
    expect(api.importUpdate).not.toHaveBeenCalled();

    await act(async () => { fireEvent.change(input, { target: { files: [sig, pkg] } }); });
    expect(api.importUpdate).toHaveBeenCalledWith(pkg, 'c2ln');
    expect(await screen.findByText(/v0\.9\.0 is older than the running version/)).toBeInTheDocument();
    expect(screen.queryByText(/Select two files together/)).not.toBeInTheDocument();

    vi.mocked(api.importUpdate).mockRejectedValueOnce(
      new ApiError(400, '{"detail":"Signature check failed."}'));
    await act(async () => { fireEvent.change(input, { target: { files: [sig, pkg] } }); });
    expect(await screen.findByText('Signature check failed.')).toBeInTheDocument();
  });

  it('AAR tab lists sessions newest-first and shows the selected session transmissions', async () => {
    (api.sessions as any).mockResolvedValue([
      { id: 's-old', name: 'Old Ex', started_at: '2026-06-01T09:00:00+00:00', ended_at: '2026-06-01T10:00:00+00:00', event_count: 2 },
      { id: 's-new', name: 'New Ex', started_at: '2026-06-05T09:00:00+00:00', ended_at: null, event_count: 5 },
    ]);
    (api.events as any).mockResolvedValue([makeEvent()]);

    await act(async () => {
      render(<InstructorConsole timezone="UTC" mustChangePassword={false} onTimezone={vi.fn()} onLogout={vi.fn()} />);
    });
    await act(async () => {
      fireEvent.click(screen.getByRole('tab', { name: 'AAR' }));
    });

    // Both sessions are listed; the newest is pre-selected (appears in the bar
    // title too) and its transmissions are fetched and rendered.
    expect(await screen.findByText('Old Ex')).toBeInTheDocument();
    expect(screen.getAllByText('New Ex').length).toBeGreaterThanOrEqual(1);
    expect(api.events).toHaveBeenCalledWith('s-new');
    expect(await screen.findByText('helo wrld')).toBeInTheDocument();
  });

  it('AAR export buttons download the selected session in the chosen format', async () => {
    (api.sessions as any).mockResolvedValue([
      { id: 's-1', name: 'Range Day', started_at: '2026-06-05T09:00:00+00:00', ended_at: null, event_count: 1 },
    ]);
    (api.events as any).mockResolvedValue([makeEvent()]);

    await act(async () => {
      render(<InstructorConsole timezone="UTC" mustChangePassword={false} onTimezone={vi.fn()} onLogout={vi.fn()} />);
    });
    await act(async () => {
      fireEvent.click(screen.getByRole('tab', { name: 'AAR' }));
    });
    await screen.findAllByText('Range Day');

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: /export zip/i }));
    });
    expect(api.exportSession).toHaveBeenCalledWith('s-1', 'zip', 'Range Day');

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: /export csv/i }));
    });
    expect(api.exportSession).toHaveBeenCalledWith('s-1', 'csv', 'Range Day');

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: /export text/i }));
    });
    expect(api.exportSession).toHaveBeenCalledWith('s-1', 'text', 'Range Day');
  });

  it('AAR tab shows an empty state when no sessions have been recorded', async () => {
    (api.sessions as any).mockResolvedValue([]);

    await act(async () => {
      render(<InstructorConsole timezone="UTC" mustChangePassword={false} onTimezone={vi.fn()} onLogout={vi.fn()} />);
    });
    await act(async () => {
      fireEvent.click(screen.getByRole('tab', { name: 'AAR' }));
    });

    expect(await screen.findByText('No sessions recorded yet. Start a session in the Radios tab to begin recording.')).toBeInTheDocument();
  });
});

describe('running event log timestamps', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  afterEach(() => {
    cleanup();
  });

  // Scope to the event's own row: session divider rows carry a stamp too, so a
  // bare text query matches more than one element.
  async function eventRowText(): Promise<string> {
    const cell = await screen.findByText('helo wrld');
    return cell.closest('.logrow')!.textContent ?? '';
  }

  it('shows the date alongside the time', async () => {
    (api.recentEvents as any).mockResolvedValueOnce([makeEvent()]);

    await act(async () => {
      render(<InstructorConsole timezone="UTC" mustChangePassword={false} onTimezone={vi.fn()} onLogout={vi.fn()} />);
    });

    // timestamp_start is 2026-06-05T12:00:00+00:00. Assert the two spans
    // exactly, so the DD MMM YY HH:MM:SS shape itself is pinned.
    const cell = await screen.findByText('helo wrld');
    const row = cell.closest('.logrow')!;
    expect(row.querySelector('.logstamp__date')!.textContent).toBe('05 Jun 26');
    expect(row.querySelector('.logstamp')!.children[1].textContent).toBe('12:00:00');
  });

  it('renders the stamp in the configured display timezone, not UTC', async () => {
    (api.recentEvents as any).mockResolvedValueOnce([makeEvent()]);

    await act(async () => {
      render(<InstructorConsole timezone="Australia/Sydney" mustChangePassword={false} onTimezone={vi.fn()} onLogout={vi.fn()} />);
    });

    // 12:00 UTC on 5 Jun is 22:00 the same day in Sydney (UTC+10, no DST in June).
    expect(await eventRowText()).toContain('05 Jun 26');
    expect(await eventRowText()).toContain('22:00:00');
  });

  it('rolls the date over with the timezone, not just the clock', async () => {
    // 22:30 UTC on 5 Jun is 08:30 on the *6th* in Sydney — the case a time-only
    // stamp cannot express, and the reason the date is here.
    (api.recentEvents as any).mockResolvedValueOnce([
      makeEvent({ timestamp_start: '2026-06-05T22:30:00+00:00' }),
    ]);

    await act(async () => {
      render(<InstructorConsole timezone="Australia/Sydney" mustChangePassword={false} onTimezone={vi.fn()} onLogout={vi.fn()} />);
    });

    expect(await eventRowText()).toContain('06 Jun 26');
    expect(await eventRowText()).toContain('08:30:00');
  });

  it('falls back to the stored UTC text when the timezone is rejected', async () => {
    (api.recentEvents as any).mockResolvedValueOnce([makeEvent()]);

    await act(async () => {
      render(<InstructorConsole timezone="Not/AZone" mustChangePassword={false} onTimezone={vi.fn()} onLogout={vi.fn()} />);
    });

    expect(await eventRowText()).toContain('05 Jun 26');
    expect(await eventRowText()).toContain('12:00:00');
  });

  it('keys each radio from its own numpad key, and nothing else', async () => {
    const radio = (n: number) => ({
      radio_id: `instr-${n}`,
      name: `Radio ${n}`,
      is_instructor: true,
      frequency: `${n}0.0000 MHz`,
      frequency_hz: n * 10e6,
      band_region: 'VHF',
      mode: 'Plain',
      status: 'idle',
      rx_noise: true,
    });
    (api.instructorRadios as any).mockResolvedValueOnce([radio(1), radio(2)]);

    await act(async () => {
      render(<InstructorConsole timezone="UTC" mustChangePassword={false} onTimezone={vi.fn()} onLogout={vi.fn()} />);
    });
    const sock = (PivotSocket as any).mock.results[0].value;

    // Each card advertises its own key.
    expect(screen.getByLabelText('Push to talk on Radio 2')).toHaveTextContent('HOLD · NUMPAD 2');

    await act(async () => { fireEvent.keyDown(window, { code: 'Numpad2' }); });
    expect(sock.instrPttStart).toHaveBeenCalledWith('instr-2', '20.0000 MHz', 'Plain');
    fireEvent.keyUp(window, { code: 'Numpad2' });
    expect(sock.instrPttEnd).toHaveBeenCalledWith('instr-2');

    // The old Shift+number binding is gone, and a numpad key with no radio
    // behind it does nothing.
    sock.instrPttStart.mockClear();
    await act(async () => { fireEvent.keyDown(window, { code: 'Digit1', shiftKey: true }); });
    await act(async () => { fireEvent.keyDown(window, { code: 'Numpad5' }); });
    expect(sock.instrPttStart).not.toHaveBeenCalled();
  });

  it('can start and stop a session with confirmation', async () => {
    vi.mocked(api.startSession).mockResolvedValueOnce({ id: 'sess-123' });
    vi.mocked(api.endSession).mockResolvedValueOnce({} as any);

    await act(async () => {
      render(<InstructorConsole timezone="UTC" mustChangePassword={false} onTimezone={vi.fn()} onLogout={vi.fn()} />);
    });

    const sessionInput = screen.getByPlaceholderText('Session name');
    await act(async () => {
      fireEvent.change(sessionInput, { target: { value: 'Alpha Exercise' } });
      fireEvent.click(screen.getByRole('button', { name: 'Start Session' }));
    });

    expect(api.startSession).toHaveBeenCalledWith('Alpha Exercise');
    expect(screen.getByRole('button', { name: 'Stop Session' })).toBeInTheDocument();

    const confirmSpy = vi.spyOn(window, 'confirm').mockImplementation(() => false);
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Stop Session' }));
    });
    expect(confirmSpy).toHaveBeenCalledWith('Are you sure you want to stop the current session?');
    expect(api.endSession).not.toHaveBeenCalled();

    confirmSpy.mockImplementation(() => true);
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Stop Session' }));
    });
    expect(api.endSession).toHaveBeenCalled();
    expect(screen.getByRole('button', { name: 'Start Session' })).toBeInTheDocument();
    confirmSpy.mockRestore();
  });

  it('can add and remove an instructor radio with confirmation', async () => {
    const mockRadio = {
      radio_id: 'instr-1',
      name: 'Radio 1',
      is_instructor: true,
      frequency: '30.0000 MHz',
      frequency_hz: 30000000,
      band_region: 'VHF',
      mode: 'Plain',
      status: 'idle',
      rx_noise: true,
    };
    vi.mocked(api.addInstructorRadio).mockResolvedValueOnce(mockRadio as any);
    vi.mocked(api.removeInstructorRadio).mockResolvedValueOnce({} as any);

    await act(async () => {
      render(<InstructorConsole timezone="UTC" mustChangePassword={false} onTimezone={vi.fn()} onLogout={vi.fn()} />);
    });

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: /add radio/i }));
    });
    expect(api.addInstructorRadio).toHaveBeenCalled();
    expect(await screen.findByRole('button', { name: 'Push to talk on Radio 1' })).toBeInTheDocument();

    const confirmSpy = vi.spyOn(window, 'confirm').mockImplementation(() => false);
    const removeBtn = screen.getByRole('button', { name: 'Remove radio Radio 1' });
    await act(async () => {
      fireEvent.click(removeBtn);
    });
    expect(confirmSpy).toHaveBeenCalledWith('Are you sure you want to remove this radio?');
    expect(api.removeInstructorRadio).not.toHaveBeenCalled();

    confirmSpy.mockImplementation(() => true);
    await act(async () => {
      fireEvent.click(removeBtn);
    });
    expect(api.removeInstructorRadio).toHaveBeenCalledWith('instr-1');
    confirmSpy.mockRestore();
  });
});


describe('instructor transmission readiness', () => {
  const radio = {
    radio_id: 'instr-ready', name: 'Training radio', is_instructor: true,
    frequency: '30.0000 MHz', frequency_hz: 30_000_000, band_region: 'VHF',
    mode: 'Plain', status: 'idle', rx_noise: true,
  };

  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.instructorRadios).mockResolvedValue([radio] as any);
    vi.mocked(api.recentEvents).mockResolvedValue([]);
    vi.mocked(api.sessions).mockResolvedValue([]);
    vi.mocked(api.terminals).mockResolvedValue({ session_active: false, terminals: [] } as any);
  });
  afterEach(cleanup);

  async function openConsole() {
    await act(async () => {
      render(<InstructorConsole timezone="UTC" mustChangePassword={false} onTimezone={vi.fn()} onLogout={vi.fn()} />);
    });
    return {
      socket: (PivotSocket as any).mock.results[0].value,
      audio: (AudioIO as any).mock.results[0].value,
      ptt: screen.getByRole('button', { name: 'Push to talk on Training radio' }),
    };
  }

  it('blocks keyboard transmission without a microphone and releases a hold when input is lost', async () => {
    const { socket, audio, ptt } = await openConsole();
    await act(async () => audio.setMicState({ status: 'error', error: 'Microphone permission is blocked.', deviceId: '' }));
    expect(ptt).toBeDisabled();
    expect(screen.getByText('Microphone permission is blocked.')).toBeInTheDocument();
    await act(async () => fireEvent.keyDown(window, { code: 'Numpad1' }));
    expect(audio.startCapture).not.toHaveBeenCalled();
    expect(socket.instrPttStart).not.toHaveBeenCalled();

    await act(async () => audio.setMicState({ status: 'ready', error: null, deviceId: '' }));
    await act(async () => fireEvent.keyDown(window, { code: 'Numpad1' }));
    expect(socket.instrPttStart).toHaveBeenCalledWith('instr-ready', '30.0000 MHz', 'Plain');
    await act(async () => socket.emit('ptt_started', { radio_id: 'instr-ready', sync_applies: false }));
    expect(ptt).toHaveAttribute('aria-pressed', 'true');
    await act(async () => audio.setMicState({ status: 'error', error: 'Microphone disconnected.', deviceId: '' }));
    expect(socket.instrPttEnd).toHaveBeenCalledWith('instr-ready');
    expect(audio.stopCapture).toHaveBeenCalled();
    expect(ptt).toBeDisabled();
    expect(ptt).toHaveAttribute('aria-pressed', 'false');
  });

  it('ends an active transmission on disconnect and requires a new hold after reconnecting', async () => {
    const { socket, audio, ptt } = await openConsole();
    await act(async () => fireEvent.keyDown(window, { code: 'Numpad1' }));
    await act(async () => socket.emit('ptt_started', { radio_id: 'instr-ready', sync_applies: false }));
    expect(ptt).toHaveAttribute('aria-pressed', 'true');
    await act(async () => socket.emit('close', {}));
    expect(socket.instrPttEnd).toHaveBeenCalledWith('instr-ready');
    expect(audio.stopCapture).toHaveBeenCalled();
    expect(ptt).toBeDisabled();
    expect(screen.getByText(/Connection to the server lost/)).toBeInTheDocument();
    socket.instrPttStart.mockClear();
    await act(async () => socket.emit('welcome', { role: 'instructor' }));
    expect(ptt).not.toBeDisabled();
    expect(ptt).toHaveAttribute('aria-pressed', 'false');
    expect(socket.instrPttStart).not.toHaveBeenCalled();
    await act(async () => fireEvent.keyDown(window, { code: 'Numpad1' }));
    expect(socket.instrPttStart).toHaveBeenCalledTimes(1);
    await act(async () => fireEvent.keyUp(window, { code: 'Numpad1' }));
  });
});


describe('instructor request failures', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.instructorRadios).mockResolvedValue([]);
    vi.mocked(api.recentEvents).mockResolvedValue([]);
    vi.mocked(api.sessions).mockResolvedValue([]);
    vi.mocked(api.terminals).mockResolvedValue({ session_active: false, terminals: [] } as any);
    vi.mocked(api.getConfig).mockResolvedValue({});
    vi.mocked(api.updateSettings).mockResolvedValue({ applied: {} });
  });
  afterEach(cleanup);

  it('retries console loading rather than reporting an empty successful session', async () => {
    vi.mocked(api.instructorRadios).mockRejectedValueOnce(new TypeError('Failed to fetch'));
    await act(async () => {
      render(<InstructorConsole timezone="UTC" mustChangePassword={false} onTimezone={vi.fn()} onLogout={vi.fn()} />);
    });
    expect(screen.getByRole('button', { name: 'Start Session' })).toBeDisabled();
    expect(screen.getByRole('alert')).toHaveTextContent('Cannot reach the server');
    await act(async () => fireEvent.click(screen.getByRole('button', { name: 'Retry console data' })));
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Start Session' })).not.toBeDisabled();
  });

  it('keeps settings disabled until a failed load is retried successfully', async () => {
    vi.mocked(api.getConfig).mockRejectedValueOnce(new TypeError('Failed to fetch'));
    await act(async () => {
      render(<InstructorConsole timezone="UTC" mustChangePassword={true} onTimezone={vi.fn()} onLogout={vi.fn()} />);
    });
    expect(screen.getByRole('button', { name: 'Save Settings' })).toBeDisabled();
    expect(screen.getByRole('alert')).toHaveTextContent('Cannot reach the server');
    await act(async () => fireEvent.click(screen.getByRole('button', { name: 'Retry settings' })));
    expect(screen.getByRole('button', { name: 'Save Settings' })).not.toBeDisabled();
  });

  it('reports failed saves without claiming success and allows retry', async () => {
    vi.mocked(api.updateSettings).mockRejectedValueOnce(new TypeError('Failed to fetch'));
    await act(async () => {
      render(<InstructorConsole timezone="UTC" mustChangePassword={true} onTimezone={vi.fn()} onLogout={vi.fn()} />);
    });
    await act(async () => fireEvent.click(screen.getByRole('button', { name: 'Save Settings' })));
    expect(screen.getByRole('alert')).toHaveTextContent('Cannot reach the server');
    expect(screen.queryByRole('button', { name: 'Saved ✓' })).not.toBeInTheDocument();
    await act(async () => fireEvent.click(screen.getByRole('button', { name: 'Save Settings' })));
    expect(screen.getByRole('button', { name: 'Saved ✓' })).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });
});
