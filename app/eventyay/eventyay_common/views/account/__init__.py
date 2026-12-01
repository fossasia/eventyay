from .basic import (
    GeneralSettingsView,
    NotificationSettingsView,
    DesktopNotificationSettingsView,
    NotificationFlipOffView,
    HistoryView,
    DummyView,
    LanguageSwitchView,
)
from .two_factor_auth import (
    TwoFactorAuthSettingsView,
    TwoFactorAuthEnableView,
    TwoFactorAuthDisableView,
    TwoFactorAuthDeviceAddView,
    TwoFactorAuthDeviceConfirmTOTPView,
    TwoFactorAuthDeviceConfirmWebAuthnView,
    TwoFactorAuthDeviceDeleteView,
    TwoFactorAuthRegenerateEmergencyView,
)
from .oauth import (
    OAuthAuthorizedAppListView,
    OAuthAuthorizedAppRevokeView,
    OAuthOwnAppListView,
    OAuthApplicationRegistrationView,
    OAuthApplicationUpdateView,
    OAuthApplicationRollView,
    OAuthApplicationDeleteView,
)
