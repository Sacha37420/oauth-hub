from django.urls import path
from rest_framework.routers import SimpleRouter

from .views import (
    AuthorizeView,
    CallbackView,
    MeView,
    MyConnectionDetailView,
    MyConnectionListView,
    ProviderStatusView,
    ProviderViewSet,
    TokenView,
    TrustedClientViewSet,
)

from .views_ai import (
    ActivateView,
    AiListView,
    AppDefinitionView,
    ChoiceView,
    CredentialView,
    JobView,
    KeysView,
    KeyView,
    RotateView,
    RuntimeView,
)

from .views_relay import RelayChatView

from .views_smtp import (
    FallbackSmtpTestView,
    FallbackSmtpView,
    MailAppListView,
    MailAppView,
    MailSendView,
    MySmtpTestView,
    MySmtpView,
)

router = SimpleRouter()
router.register('providers', ProviderViewSet, basename='provider')
router.register('trusted-clients', TrustedClientViewSet, basename='trusted-client')

# Les routes explicites passent AVANT celles du routeur : `providers/<slug>/`
# du routeur est ancré en fin de chaîne et n'avalerait pas `…/token/`, mais
# l'ordre rend la lecture sûre sans avoir à raisonner sur les ancres.
urlpatterns = [
    path('me/', MeView.as_view()),

    # Utilisateur — ses propres connexions
    path('connections/', MyConnectionListView.as_view()),
    path('connections/<slug:slug>/', MyConnectionDetailView.as_view()),
    path('providers/<slug:slug>/authorize/', AuthorizeView.as_view()),

    # Retour du site externe — non authentifié par construction
    path('callback/<slug:slug>/', CallbackView.as_view()),

    # Apps tierces
    path('providers/<slug:slug>/token/', TokenView.as_view()),
    path('providers/<slug:slug>/status/', ProviderStatusView.as_view()),

    # IA par fournisseur « clés fixes » (chantier modal-ia, I1.3-I1.5). Chemins exacts du
    # contrat, sans barre finale après activate/rotate/job/key : lab-admin et les apps les
    # appellent tels quels, et une redirection 301 repartirait sans jeton.
    path('keys/', KeysView.as_view()),
    path('keys/<slug:slug>/credential/', CredentialView.as_view()),
    path('ai/', AiListView.as_view()),
    path('ai/apps/<str:app>/', AppDefinitionView.as_view()),
    path('ai/<str:app>/activate', ActivateView.as_view()),
    path('ai/<str:app>/rotate', RotateView.as_view()),
    path('ai/<str:app>/job', JobView.as_view()),
    path('ai/<str:app>/runtime', RuntimeView.as_view()),
    path('ai/<str:app>/key', KeyView.as_view()),
    # IA au choix : fournisseur relayé (Mistral, Albert) au lieu de celui de la définition.
    path('ai/<str:app>/choice', ChoiceView.as_view()),
    path('ai/<str:app>/relay/v1/chat/completions', RelayChatView.as_view()),

    # Envoi d'emails : comptes SMTP, apps autorisées, envoi pour une app.
    path('smtp/', MySmtpView.as_view()),
    path('smtp/test', MySmtpTestView.as_view()),
    path('smtp/fallback/', FallbackSmtpView.as_view()),
    path('smtp/fallback/test', FallbackSmtpTestView.as_view()),
    path('smtp/apps/', MailAppListView.as_view()),
    path('smtp/apps/<str:app>/', MailAppView.as_view()),
    path('mail/send', MailSendView.as_view()),

    *router.urls,
]
