import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import vm from 'node:vm';

const source = await readFile(new URL('./profile.js', import.meta.url), 'utf8');

function createProfileForm({ avatar = '', clearChecked = false } = {}) {
    const image = { dataset: { avatar }, src: avatar };
    const link = { href: avatar, dataset: { lightbox: avatar } };
    const wrapper = {
        classList: {
            added: [],
            removed: [],
            add(name) { this.added.push(name); },
            remove(name) { this.removed.push(name); },
        },
        querySelector(selector) {
            assert.equal(selector, 'a');
            return link;
        },
    };
    const checkbox = clearChecked === null ? null : { checked: clearChecked };
    const form = {
        querySelector(selector) {
            if (selector === 'input[type=checkbox]') return checkbox;
            if (selector === 'img') return image;
            if (selector === '.form-image-preview') return wrapper;
            throw new Error(`Unexpected selector: ${selector}`);
        },
    };
    return { checkbox, form, image, link, wrapper };
}

function loadUpdateFileInput(profile) {
    const readers = [];
    const document = {
        querySelector(selector) {
            if (selector === '.avatar-form img') return profile.image;
            if (selector === '.avatar-form .form-image-preview') return profile.wrapper;
            throw new Error(`Unexpected selector: ${selector}`);
        },
    };
    class MockFileReader {
        constructor() {
            readers.push(this);
        }

        readAsDataURL(file) {
            this.file = file;
            this.onload({ target: { result: 'data:image/png;base64,preview' } });
        }
    }
    const context = { FileReader: MockFileReader, document, onReady() {} };
    vm.runInNewContext(`${source}\nglobalThis.updateFileInputUnderTest = updateFileInput;`, context);
    return { readers, updateFileInput: context.updateFileInputUnderTest };
}

test('new speaker without a clear checkbox still gets a FileReader preview', () => {
    const profile = createProfileForm({ clearChecked: null });
    const { readers, updateFileInput } = loadUpdateFileInput(profile);
    const file = { name: 'speaker.png' };
    const input = {
        value: 'C:\\fakepath\\speaker.png',
        files: [file],
        closest(selector) {
            assert.equal(selector, '.avatar-form');
            return profile.form;
        },
    };

    assert.doesNotThrow(() => updateFileInput({ target: input }));
    assert.equal(readers.length, 1);
    assert.equal(readers[0].file, file);
    assert.equal(profile.image.src, 'data:image/png;base64,preview');
    assert.equal(profile.link.href, 'data:image/png;base64,preview');
    assert.equal(profile.link.dataset.lightbox, 'data:image/png;base64,preview');
    assert.deepEqual(profile.wrapper.classList.removed, ['d-none']);
});

test('choosing a replacement clears the existing avatar checkbox', () => {
    const profile = createProfileForm({ avatar: '/media/avatar.png', clearChecked: true });
    const { updateFileInput } = loadUpdateFileInput(profile);
    const input = {
        value: 'C:\\fakepath\\replacement.png',
        files: [{ name: 'replacement.png' }],
        closest: () => profile.form,
    };

    updateFileInput({ target: input });

    assert.equal(profile.checkbox.checked, false);
});

test('clearing a selected file restores the existing avatar and clears its checkbox', () => {
    const profile = createProfileForm({ avatar: '/media/avatar.png', clearChecked: true });
    const { updateFileInput } = loadUpdateFileInput(profile);
    const input = {
        value: '',
        files: [],
        closest: () => profile.form,
    };

    updateFileInput({ target: input });

    assert.equal(profile.image.src, '/media/avatar.png');
    assert.equal(profile.link.href, '/media/avatar.png');
    assert.equal(profile.checkbox.checked, false);
});
