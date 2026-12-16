function isTooSimilarToEmail(password, email) {
    const passLower = password.toLowerCase();
    const emailLower = email.trim().toLowerCase();
    if (!emailLower) {
        return false;
    }

    const parts = emailLower.split(/[^a-z0-9]+/).filter((part) => part.length >= 3);
    for (const part of parts) {
        if (passLower.includes(part) || (passLower.length >= 3 && part.includes(passLower))) {
            return true;
        }
    }

    return false;
}

export function initPasswordRules(root = document) {
    const helpContainer = root.querySelector('.js-password-rules');
    if (!helpContainer) {
        return;
    }

    const form = helpContainer.closest('form');
    if (!form) {
        return;
    }

    const passwordInput = form.querySelector('input[name="password1"]');
    const emailInput = form.querySelector('input[name="email"]');
    if (!passwordInput) {
        return;
    }

    const items = helpContainer.querySelectorAll('li');
    if (items.length < 4) {
        return;
    }

    // Order matches Django's AUTH_PASSWORD_VALIDATORS:
    // 0: UserAttributeSimilarityValidator, 1: MinimumLengthValidator,
    // 2: CommonPasswordValidator (server-side only), 3: NumericPasswordValidator
    const similarityItem = items[0];
    const lengthItem = items[1];
    const numericItem = items[3];

    const updateRules = () => {
        const password = passwordInput.value;
        const email = emailInput ? emailInput.value : '';
        const hasPassword = password.length > 0;

        similarityItem.classList.toggle('is-satisfied', hasPassword && !isTooSimilarToEmail(password, email));
        lengthItem.classList.toggle('is-satisfied', password.length >= 8);
        numericItem.classList.toggle('is-satisfied', hasPassword && !/^\d+$/.test(password));
    };

    passwordInput.addEventListener('input', updateRules);
    if (emailInput) {
        emailInput.addEventListener('input', updateRules);
    }

    updateRules();
}

initPasswordRules();
