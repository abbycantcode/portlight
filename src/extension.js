// SPDX-License-Identifier: GPL-3.0-or-later
import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Pango from 'gi://Pango';
import St from 'gi://St';

import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as PanelMenu from 'resource:///org/gnome/shell/ui/panelMenu.js';
import {ensureActorVisibleInScrollView} from 'resource:///org/gnome/shell/misc/animationUtils.js';

const CENTER = Clutter.ActorAlign.CENTER;
const START = Clutter.ActorAlign.START;
const BATCH = 60;
const PERIOD = 4;

function box(style, vertical = false, params = {}) {
    const direction = 'orientation' in St.BoxLayout.prototype
        ? {orientation: vertical ? Clutter.Orientation.VERTICAL : Clutter.Orientation.HORIZONTAL}
        : {vertical};
    return new St.BoxLayout({style_class: style, ...direction, ...params});
}

function label(text, style = '', params = {}) {
    const item = new St.Label({text, style_class: style, y_align: CENTER, ...params});
    item.clutter_text.ellipsize = Pango.EllipsizeMode.END;
    return item;
}

function icon(name, size = 16) {
    return new St.Icon({icon_name: name, icon_size: size, y_align: CENTER});
}

function button(child, style, name, callback) {
    const b = new St.Button({
        style_class: `pl-button ${style}`, can_focus: true, track_hover: true,
        accessible_name: name, y_align: CENTER, child,
    });
    b.connect('clicked', callback);
    return b;
}

function pair(left, right, style = 'pl-pair') {
    const wrapper = box(style);
    wrapper.add_child(left);
    wrapper.add_child(right);
    return wrapper;
}

function key(row) {
    return [row.inode, row.pid, row.start, row.process, row.protocol, row.address, row.port, row.scope].join('/');
}

function endpoint(row) {
    return row.address.includes(':') ? `[${row.address}]:${row.port}` : `${row.address}:${row.port}`;
}

function matches(row, query) {
    const values = [endpoint(row), row.protocol, row.user, row.pid, row.process,
        row.service, row.locked ? 'protected' : ''].join(' ').toLowerCase();
    return query.every(term => values.includes(term));
}

class PortMenu {
    constructor(extension) {
        this._path = extension.path;
        this._rows = [];
        this._filter = 'All';
        this._mine = false;
        this._sort = 'port';
        this._ascending = true;
        this._limit = BATCH;
        this._paused = false;
        this._busy = false;
        this._open = false;
        this._force = new Set();
        this._notice = '';
        this._settleUntil = 0;
        this._error = '';
        this._loaded = false;
        this._timer = 0;
        this._timeout = 0;
        this._buttons = new Map();
        this._headers = new Map();

        const panel = new PanelMenu.Button(0.5, extension.metadata.name);
        this._panel = panel;
        panel.add_child(new St.Icon({
            gicon: Gio.icon_new_for_string(`${this._path}/icons/portlight-symbolic.svg`),
            style_class: 'system-status-icon',
        }));
        panel.menu.actor.add_style_class_name('portlight-menu');
        const root = box('pl-root', true);
        panel.menu.box.add_child(root);
        this._root = root;
        this._buildHeader(root);
        this._buildList(root);
        this._buildFooter(root);
        this._draw();
        panel.menu.connect('open-state-changed', (_menu, open) => this._onOpen(open));
        panel.menu.actor.connect('captured-event', (_actor, e) => this._onKey(e));
        Main.panel.addToStatusArea(extension.uuid, panel);
    }

    _buildHeader(root) {
        const header = box('pl-header');
        header.add_child(new St.Icon({
            gicon: Gio.icon_new_for_string(`${this._path}/icons/portlight.svg`),
            icon_size: 30, y_align: CENTER,
        }));
        header.add_child(label('Portlight', 'pl-title', {x_expand: true}));
        this._liveText = label('Live');
        this._live = button(pair(new St.Widget({style_class: 'pl-dot', y_align: CENTER}),
            this._liveText), 'pl-live', 'Pause automatic refresh', () => {
            this._paused = !this._paused;
            this._updateTimer();
            this._setStatus();
            if (!this._paused)
                this._request();
        });
        header.add_child(this._live);
        this._refresh = button(icon('view-refresh-symbolic', 17), 'pl-icon',
            'Refresh ports (Ctrl+R)', () => this._request());
        header.add_child(this._refresh);
        root.add_child(header);

        this._search = new St.Entry({
            style_class: 'pl-search', hint_text: 'Search port, process, address or PID',
            can_focus: true, x_expand: true, accessible_name: 'Search ports',
        });
        this._search.set_primary_icon(icon('system-search-symbolic'));
        this._search.connect('secondary-icon-clicked', () => {
            this._search.set_text('');
            this._search.grab_key_focus();
        });
        this._search.clutter_text.connect('text-changed', () => {
            this._search.set_secondary_icon(this._search.get_text()
                ? icon('edit-clear-symbolic') : null);
            this._resetView();
        });
        root.add_child(this._search);

        const filters = box('pl-filters');
        const tabs = box('pl-tabs');
        for (const name of ['All', 'TCP', 'UDP']) {
            const b = button(label(name), 'pl-tab', name, () => {
                this._filter = name;
                this._resetView();
            });
            this._buttons.set(name, b);
            tabs.add_child(b);
        }
        filters.add_child(tabs);
        filters.add_child(new St.Widget({x_expand: true}));
        this._mineButton = button(pair(icon('avatar-default-symbolic', 14), label('Mine')),
            'pl-mine', 'Show only my sockets', () => {
                this._mine = !this._mine;
                this._resetView();
            });
        filters.add_child(this._mineButton);
        root.add_child(filters);
    }

    _buildList(root) {
        const titles = box('pl-titles');
        for (const [field, name] of [['port', 'PORT'], ['process', 'PROCESS']]) {
            const title = button(label(name), `pl-head pl-${field}-head`, `Sort by ${field}`, () => {
                this._ascending = this._sort === field ? !this._ascending : true;
                this._sort = field;
                this._resetView();
            });
            title.x_align = START;
            this._headers.set(field, title);
            const column = box(`pl-${field}-column`, false, {x_expand: field === 'process'});
            column.add_child(title);
            titles.add_child(column);
        }
        titles.add_child(label('ACTION', 'pl-action-head'));
        root.add_child(titles);
        this._list = box('pl-list', true);
        this._scroll = new St.ScrollView({
            style_class: 'pl-scroll', overlay_scrollbars: true, x_expand: true,
            hscrollbar_policy: St.PolicyType.NEVER, vscrollbar_policy: St.PolicyType.AUTOMATIC,
        });
        this._scroll.set_child(this._list);
        root.add_child(this._scroll);
    }

    _buildFooter(root) {
        this._confirmBar = box('pl-confirm');
        this._question = label('', 'pl-question', {x_expand: true});
        this._question.clutter_text.line_wrap = true;
        this._question.clutter_text.ellipsize = Pango.EllipsizeMode.NONE;
        this._confirmBar.add_child(this._question);
        this._cancel = button(label('Cancel'), 'pl-cancel', 'Cancel', () => this._cancelConfirm());
        this._accept = button(label('Stop'), 'pl-accept', 'Confirm stop', () => {
            if (this._pending) {
                const {row, action} = this._pending;
                this._cancelConfirm();
                this._request({row, action, confirmed: true});
            }
        });
        this._confirmBar.add_child(this._accept);
        // A second click in the action column should land on Cancel.
        this._confirmBar.add_child(this._cancel);
        this._confirmBar.hide();
        root.add_child(this._confirmBar);
        this._footer = box('pl-footer');
        this._summary = label('', 'pl-summary', {x_expand: true});
        this._footer.add_child(this._summary);
        this._footnote = label('', 'pl-footnote');
        this._footer.add_child(this._footnote);
        root.add_child(this._footer);
    }

    _onOpen(open) {
        this._open = open;
        this._updateTimer();
        if (open) {
            const monitor = Main.layoutManager.findMonitorForActor(this._panel) ?? Main.layoutManager.primaryMonitor;
            const scale = St.ThemeContext.get_for_stage(global.stage).scale_factor;
            this._available = Math.max(115, Math.floor(monitor.height / scale) - 318);
            this._sizeList();
            this._root.style = `width: ${Math.min(450, Math.max(335, Math.floor(monitor.width / scale) - 56))}px;`;
            // The menu manager takes focus after the open signal returns.
            this._focusId = GLib.idle_add(GLib.PRIORITY_DEFAULT_IDLE, () => {
                this._focusId = 0;
                this._search.grab_key_focus();
                return GLib.SOURCE_REMOVE;
            });
            this._request();
        } else {
            this._cancelFocus();
            this._cancelConfirm();
            this._clearMessage();
            this._force.clear();
            this._rows = [];
            this._missing = '';
            this._error = '';
            this._loaded = false;
            this._search.set_text('');
            if (!this._busy)
                this._abort();
            this._resetView();
        }
    }

    _cancelFocus() {
        if (this._focusId)
            GLib.Source.remove(this._focusId);
        this._focusId = 0;
    }

    _sizeList() {
        if (!this._open)
            return;
        const row = this._list.get_children().find(a => a.has_style_class_name('pl-container') &&
            !a.has_style_class_name('pl-expanded'));
        const scale = St.ThemeContext.get_for_stage(global.stage).scale_factor;
        const rowHeight = row ? Math.ceil(row.get_preferred_height(-1)[1] / scale) : 62;
        const height = Math.min(this._available, Math.max(1, Math.min(7,
            Math.floor(this._available / rowHeight))) * rowHeight);
        this._scroll.style = `max-height: ${height}px;`;
    }

    _onKey(e) {
        if (e.type() !== Clutter.EventType.KEY_PRESS)
            return Clutter.EVENT_PROPAGATE;
        const symbol = e.get_key_symbol();
        const ctrl = e.get_state() & Clutter.ModifierType.CONTROL_MASK;
        if (symbol === Clutter.KEY_Escape && this._pending)
            this._cancelConfirm();
        else if (symbol === Clutter.KEY_Escape && this._search.get_text())
            this._search.set_text('');
        else if (ctrl && symbol === Clutter.KEY_r)
            this._request();
        else if (ctrl && symbol === Clutter.KEY_f)
            this._search.grab_key_focus();
        else
            return Clutter.EVENT_PROPAGATE;
        return Clutter.EVENT_STOP;
    }

    _updateTimer() {
        if (this._timer)
            GLib.Source.remove(this._timer);
        this._timer = 0;
        if (this._open && !this._paused) {
            this._timer = GLib.timeout_add_seconds(GLib.PRIORITY_DEFAULT, PERIOD, () => {
                if (!this._child && !this._pending)
                    this._request({action: 'list'}, true);
                return GLib.SOURCE_CONTINUE;
            });
        }
    }

    _abort() {
        if (this._timeout)
            GLib.Source.remove(this._timeout);
        this._timeout = 0;
        if (this._child) {
            this._child.force_exit();
            this._child = null;
        }
    }

    _request(request = {action: 'list'}, automatic = false) {
        if (!this._open || this._busy)
            return;
        this._abort();
        this._cancelConfirm();
        this._busy = request.action !== 'list';
        if (this._busy)
            this._message(`Stopping PID ${request.row.pid}…`, 10000);
        else if (!automatic)
            this._message('Refreshing…', 1000);
        this._setStatus();
        try {
            const flags = Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_PIPE |
                          Gio.SubprocessFlags.STDIN_PIPE;
            const python = GLib.find_program_in_path('python3') ?? '/usr/bin/python3';
            const child = Gio.Subprocess.new([python, '-IS', `${this._path}/ports.py`, 'request'], flags);
            this._child = child;
            this._timeout = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 10000, () => {
                this._timeout = 0;
                this._abort();
                this._failed(this._busy ? 'Stop timed out. Refresh to check the port.'
                    : 'Refresh timed out. Check access to /proc.');
                return GLib.SOURCE_REMOVE;
            });
            child.communicate_utf8_async(JSON.stringify(request), null, (source, response) => {
                if (source !== this._child)
                    return;
                GLib.Source.remove(this._timeout);
                this._timeout = 0;
                this._child = null;
                this._busy = false;
                try {
                    const [, output] = source.communicate_utf8_finish(response);
                    const payload = JSON.parse(output);
                    if (payload.error || !source.get_successful() || !Array.isArray(payload.rows))
                        this._failed(payload.error || 'Could not read ports. Try refreshing.');
                    else
                        this._receive(payload, request);
                } catch (e) {
                    console.warn(`Portlight: ${e.message}`);
                    this._failed('Cannot read ports. Check Python 3 and /proc.');
                }
            });
        } catch {
            this._failed('Could not start the helper. Install Python 3.');
        }
    }

    _failed(message) {
        this._busy = false;
        this._clearMessage();
        this._force.clear();
        this._missing = '';
        this._error = message;
        this._rows = [];
        this._draw();
    }

    _receive(payload, request) {
        if (!this._open)
            return;
        this._rows = payload.rows;
        if (this._force.size) {
            const active = this._rows.filter(r => !r.locked).map(key);
            this._force = new Set(active.filter(id => this._force.has(id)));
        }
        this._error = '';
        this._loaded = true;
        this._missing = payload.missing.length ? `Missing: ${payload.missing.join(', ')}` : '';
        if (payload.message) {
            // A double-click must not hit the next row as a stopped process vanishes.
            this._settleUntil = GLib.get_monotonic_time() + 650000;
            this._message(payload.message, 5500, payload.outcome !== 'free');
            if (payload.outcome === 'busy')
                this._force.add(key(request.row));
        } else if (this._notice === 'Refreshing…') {
            this._clearMessage();
        }
        this._draw();
    }

    _clearMessage() {
        if (this._noticeTimer)
            GLib.Source.remove(this._noticeTimer);
        this._noticeTimer = 0;
        this._notice = '';
    }

    _message(text, ms, warning = false) {
        this._clearMessage();
        this._notice = text;
        this._warning = warning;
        this._noticeTimer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, ms, () => {
            this._noticeTimer = 0;
            this._notice = '';
            this._setStatus();
            return GLib.SOURCE_REMOVE;
        });
        this._setStatus();
    }

    _setStatus() {
        this._liveText.text = this._error ? 'Error' : this._paused ? 'Paused' : 'Live';
        this._live.checked = !!this._error || this._paused;
        this._live.accessible_name = this._paused ? 'Resume automatic refresh' : 'Pause automatic refresh';
        this._summary.text = this._notice || (this._error ? 'Refresh failed' : this._missing || this._countText);
        const warning = this._notice ? this._warning : this._missing;
        this._summary.style_class = warning ? 'pl-summary pl-warning' : 'pl-summary';
        this._footnote.text = this._paused ? 'Auto-refresh off' : `Every ${PERIOD}s`;
        this._footnote.visible = !this._notice && !this._error;
    }

    _resetView() {
        this._limit = BATCH;
        this._expanded = null;
        this._cancelConfirm();
        this._scroll.vadjustment.value = 0;
        this._draw();
    }

    _draw() {
        const terms = this._search.get_text().toLowerCase().trim().split(/\s+/);
        const base = this._rows.filter(r => (!this._mine || r.mine) && matches(r, terms));
        for (const [name, b] of this._buttons) {
            const total = name === 'All' ? base.length : base.filter(r => r.protocol === name).length;
            b.checked = this._filter === name;
            b.get_child().text = `${name}  ${total}`;
            b.accessible_name = `${name}, ${total} listeners`;
        }
        this._mineButton.checked = this._mine;
        for (const [field, head] of this._headers) {
            const arrow = field === this._sort ? (this._ascending ? ' ↑' : ' ↓') : '';
            head.get_child().text = field.toUpperCase() + arrow;
        }
        const rows = base.filter(r => this._filter === 'All' || r.protocol === this._filter);
        if (this._sort === 'process')
            rows.sort((a, b) => (a.process || a.service || a.user).localeCompare(b.process || b.service || b.user));
        if (!this._ascending)
            rows.reverse();
        const locked = rows.filter(r => r.locked).length;
        const count = rows.length === this._rows.length ? rows.length : `${rows.length} of ${this._rows.length}`;
        this._countText = `${count} ${this._rows.length === 1 ? 'listener' : 'listeners'}  ·  ${locked} protected`;
        this._setStatus();

        // Rebuilding unchanged rows would steal keyboard focus.
        const visible = rows.slice(0, this._limit);
        const state = JSON.stringify([visible, rows.length, this._expanded, [...this._force], this._loaded, this._error]);
        if (state === this._lastDraw)
            return;
        this._lastDraw = state;
        this._list.destroy_all_children();
        if (!visible.length) {
            const empty = box('pl-empty', true, {x_align: CENTER});
            empty.add_child(icon(this._error ? 'dialog-warning-symbolic' : 'system-search-symbolic', 22));
            const text = this._error || (!this._loaded ? 'Looking for ports…' :
                this._rows.length ? 'No matching ports' : 'No active listeners');
            empty.add_child(label(text, 'pl-empty-text', {x_align: CENTER}));
            if (!this._error && this._rows.length) {
                empty.add_child(button(label('Clear filters'), 'pl-link', 'Clear filters', () => {
                    this._filter = 'All';
                    this._mine = false;
                    this._search.set_text('');
                    this._resetView();
                }));
            }
            this._list.add_child(empty);
        }
        for (const row of visible)
            this._addRow(row);
        if (rows.length > visible.length) {
            const more = button(label(`Show more  (${rows.length - visible.length} left)`), 'pl-link',
                'Show more listeners', () => {
                    this._limit += BATCH;
                    this._draw();
                });
            this._list.add_child(more);
        }
        this._sizeList();
    }

    _addRow(row) {
        const id = key(row);
        const container = box('pl-container', true);
        const line = box('pl-row');
        const port = box('pl-port-column pl-stack', true);
        const portLine = pair(label(String(row.port), 'pl-port'),
            label(row.protocol, `pl-proto pl-${row.protocol.toLowerCase()}`));
        portLine.add_style_class_name('pl-primary');
        port.add_child(portLine);
        port.add_child(label(row.address, 'pl-sub pl-address'));
        const process = box('pl-stack', true, {x_expand: true});
        process.add_child(label(row.process || row.service || 'Hidden process', 'pl-process'));
        const sub = row.pid ? `PID ${row.pid}  ·  ${row.user}` : `${row.user}  ·  No PID`;
        process.add_child(label(sub, 'pl-sub'));
        const content = pair(port, process, 'pl-columns');
        const toggle = () => {
            this._expanded = this._expanded === id ? null : id;
            this._cancelConfirm();
            this._draw();
        };
        const info = button(content, 'pl-info', `${endpoint(row)}, ${row.protocol}, ${row.process || row.service || row.user}, ${sub}. Details`, toggle);
        info.x_expand = true;
        content.x_expand = true;
        line.add_child(info);
        let action;
        if (row.locked) {
            action = button(icon('changes-prevent-symbolic', 15), 'pl-lock', `Protected. ${row.locked}`, toggle);
        } else {
            const force = this._force.has(id);
            const wording = force ? 'Force' : row.handles > 1 ? 'Stop…' : 'Stop';
            action = button(pair(new St.Widget({style_class: 'pl-stop-mark', y_align: CENTER}), label(wording)),
                force ? 'pl-stop pl-force' : 'pl-stop', `${wording} ${row.process}, PID ${row.pid}`,
                () => this._ask(row, force));
        }
        for (const b of [info, action])
            b.connect('key-focus-in', () => ensureActorVisibleInScrollView(this._scroll, b));
        line.add_child(action);
        container.add_child(line);
        if (this._expanded === id) {
            container.add_style_class_name('pl-expanded');
            container.add_child(this._details(row));
        }
        this._list.add_child(container);
    }

    _details(row) {
        const details = box('pl-details', true);
        const value = endpoint(row);
        const address = button(pair(icon('edit-copy-symbolic', 14), label(value)),
            'pl-link', `Copy ${value}`, () => {
                St.Clipboard.get_default().set_text(St.ClipboardType.CLIPBOARD, value);
                this._message('Address copied', 2000);
            });
        address.x_align = START;
        details.add_child(address);
        const notes = [];
        if (row.service)
            notes.push(`Unit  ${row.service}`);
        if (row.owners > 1)
            notes.push(`Shared by ${row.owners} visible processes.`);
        if (row.handles > 1)
            notes.push(`${row.handles} sockets  ·  ${row.related}`);
        if (row.locked)
            notes.push(row.locked);
        if (row.pid)
            notes.unshift(`${row.process}  ·  ${row.user}  ·  PID ${row.pid}`);
        else if (row.user.length > 12)
            notes.unshift(`Owner  ${row.user}`);
        const note = label(notes.join('\n'), 'pl-note');
        note.clutter_text.ellipsize = Pango.EllipsizeMode.NONE;
        note.clutter_text.line_wrap = true;
        note.clutter_text.line_wrap_mode = Pango.WrapMode.WORD_CHAR;
        details.add_child(note);
        return details;
    }

    _ask(row, force) {
        if (this._busy || this._pending || row.locked || GLib.get_monotonic_time() < this._settleUntil)
            return;
        if (!force && row.handles === 1) {
            this._request({action: 'stop', row});
            return;
        }
        // Freeze the rows even if a refresh is already in progress.
        this._abort();
        this._pending = {row, action: force ? 'kill' : 'stop'};
        this._question.text = force
            ? `Kill PID ${row.pid}? Unsaved work may be lost.`
            : `Stop PID ${row.pid} on all ${row.handles} sockets?`;
        if (row.related)
            this._question.text += `\n${row.related}`;
        this._accept.get_child().text = force ? 'Force kill' : 'Stop';
        this._accept.accessible_name = this._accept.get_child().text;
        this._confirmBar.show();
        this._footer.hide();
        this._cancel.grab_key_focus();
    }

    _cancelConfirm() {
        this._pending = null;
        this._confirmBar.hide();
        this._footer.show();
    }

    destroy() {
        this._open = false;
        this._updateTimer();
        this._abort();
        this._cancelFocus();
        this._clearMessage();
        this._panel.destroy();
        this._panel = null;
    }
}

export default class Portlight extends Extension {
    enable() {
        this._menu = new PortMenu(this);
    }

    disable() {
        this._menu?.destroy();
        this._menu = null;
    }
}
