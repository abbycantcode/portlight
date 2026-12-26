// SPDX-License-Identifier: GPL-3.0-or-later
// A second extension in the disposable session drives the unmodified menu.
import GLib from 'gi://GLib';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

const UUID = 'portlight@portlight.local';

function check(result, message) {
    if (!result)
        throw new Error(message);
}

export default class PanelTest extends Extension {
    enable() {
        this._timer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 100, () => {
            try {
                if (!this._step())
                    return GLib.SOURCE_CONTINUE;
                console.log('PORTLIGHT_TEST_PASS');
            } catch (e) {
                console.error(`PORTLIGHT_TEST_FAIL ${e.message}\n${e.stack}`);
            }
            this._timer = 0;
            return GLib.SOURCE_REMOVE;
        });
    }

    _step() {
        if (this._disabling)
            return !Main.panel.statusArea[UUID] && !this._menu._timer && !this._menu._child;

        const menu = Extension.lookupByUUID(UUID)?._menu;
        if (!menu)
            return false;
        if (!this._menu) {
            this._menu = menu;
            menu._panel.menu.open();
            return false;
        }
        check(!menu._error, menu._error);
        if (!menu._loaded || menu._child)
            return false;
        check(menu._list.get_n_children() === 12, 'Expected the twelve sample rows');
        if (!this._reopened) {
            menu._search.set_text('vite 5173');
            check(menu._list.get_n_children() === 1, 'Search did not narrow the list');
            menu._search.set_text('');
            menu._buttons.get('UDP').emit('clicked', 1);
            check(menu._list.get_n_children() === 3, 'UDP filter failed');
            menu._buttons.get('All').emit('clicked', 1);
            menu._live.emit('clicked', 1);
            check(!menu._timer, 'Pause left a timer running');
            menu._live.emit('clicked', 1);
            check(menu._child && menu._timer, 'Resume did not refresh');
            menu._ask({...menu._rows[0], handles: 2}, false);
            check(menu._pending && !menu._child, 'A refresh can disturb the confirmation');
            menu._panel.menu.close();
            check(!menu._pending && !menu._timer && !menu._rows.length, 'Stale state after close');
            menu._panel.menu.open();
            this._reopened = true;
            return false;
        }
        this._disabling = true;
        Main.extensionManager.disableExtension(UUID);
        return false;
    }

    disable() {
        if (this._timer)
            GLib.Source.remove(this._timer);
        this._timer = 0;
    }
}
