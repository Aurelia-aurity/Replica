import 'dart:async';

import 'package:flutter/material.dart';
import 'package:http/http.dart' as http;

import '../chat/chat_service.dart';
import '../config/app_config.dart';
import '../history/conversation.dart';
import '../history/conversation_service.dart';
import '../home/home_screen.dart';
import '../profile/persona_controller.dart';
import '../profile/persona_service.dart';
import '../services/api_client.dart';
import '../services/backend_service.dart';
import '../records/api_record_service.dart';
import '../records/http_record_transport.dart';
import '../records/record_models.dart';
import '../records/record_service.dart';
import '../settings/consent_history.dart';
import 'auth_screen.dart';
import 'auth_service.dart';
import 'preview_auth_service.dart';

/// Records of one partner when no record service is injected. A real login
/// talks to the backend records API with that login's HTTP [client]; a preview
/// login keeps synthetic records. Without a partner ([personaId] null) only
/// account deletion uses the service, and its request is not agreed yet
/// (`DELETE /account`), so the preview service stays there and `AuthGate`
/// keeps it from deleting a real account.
///
/// [client] and [baseUrl] are only read for a real login.
RecordService defaultRecordService({
  required AuthService auth,
  required String? personaId,
  required http.Client Function() client,
  required Uri Function() baseUrl,
}) {
  if (auth.isPreview || personaId == null) return PreviewRecordService();
  final httpClient = client();
  return ApiRecordService(
    client: httpClient,
    baseUrl: baseUrl(),
    auth: auth,
    personaId: personaId,
    policy: RecordPolicy.contract,
    fileTransport: HttpRecordFileTransport(client: httpClient),
  );
}

/// Record consents of the account for SC-12. A real login asks the backend
/// (`GET /records` without `persona_id`) with that login's HTTP [client]; a
/// preview login gets null, and the settings list the preview records it
/// holds instead.
///
/// [client] and [baseUrl] are only read for a real login.
ConsentHistoryService? defaultConsentHistory({
  required AuthService auth,
  required http.Client Function() client,
  required Uri Function() baseUrl,
}) {
  if (auth.isPreview) return null;
  return ApiConsentHistoryService(
    ApiClient(
      backend: BackendService(auth),
      baseUrl: baseUrl(),
      client: client(),
    ),
  );
}

/// Each account owns a separate navigation tree, including dialogs and drafts.
class AuthGate extends StatefulWidget {
  const AuthGate({
    super.key,
    required this.auth,
    required this.chat,
    this.personaServiceFactory,
    this.recordServiceFactory,
  });

  /// Replaces the record service for one partner's records (`persona_id`),
  /// or for account-wide deletion when [personaId] is null. Without it a real
  /// login uses the backend records API and a preview login synthetic data.
  final RecordService Function(String? personaId)? recordServiceFactory;
  final AuthService auth;
  final ChatService chat;

  /// Replaces the default partner service (preview data or HTTP). For tests.
  final PersonaService Function()? personaServiceFactory;
  @override
  State<AuthGate> createState() => _AuthGateState();
}

class _AuthGateState extends State<AuthGate> with WidgetsBindingObserver {
  var _navigator = GlobalKey<NavigatorState>();
  late int _generation;
  ConversationService? _history;
  PersonaController? _personas;
  http.Client? _historyClient;

  void _resetHistory() {
    _historyClient?.close();
    _historyClient = null;
    _history = null;
    _personas?.dispose();
    _personas = null;
  }

  /// One client for every HTTP adapter of this login.
  http.Client get _client => _historyClient ??= http.Client();

  PersonaController _personaController() {
    if (_personas != null) return _personas!;
    final factory = widget.personaServiceFactory;
    final backend = BackendService(widget.auth);
    final PersonaService service = factory != null
        ? factory()
        : widget.auth.isPreview
        ? MemoryPersonaService(backend: backend)
        : HttpPersonaService(
            ApiClient(
              backend: backend,
              baseUrl: AppConfig.fromEnvironment().backendBaseUrl,
              client: _client,
            ),
          );
    return _personas = PersonaController(service);
  }

  RecordService _recordService(String? personaId) =>
      widget.recordServiceFactory?.call(personaId) ??
      defaultRecordService(
        auth: widget.auth,
        personaId: personaId,
        client: () => _client,
        baseUrl: () => AppConfig.fromEnvironment().backendBaseUrl,
      );

  ConversationService _conversationService() {
    if (_history != null) return _history!;
    final backend = BackendService(widget.auth);
    final personas = _personaController();
    // One partner list per login: the one the home card loaded and SC-13
    // updates. The conversation services read it instead of asking the
    // server again, so a partner and its name are the same everywhere.
    Future<List<ConversationPersona>> heldPartners() async => [
      for (final persona in personas.personas)
        ConversationPersona(id: persona.id, name: persona.label),
    ];
    if (widget.auth.isPreview) {
      return _history = MemoryConversationService(
        backend: backend,
        chat: widget.chat,
        personaSource: heldPartners,
      );
    }
    return _history = HttpConversationService(
      backend: backend,
      baseUrl: AppConfig.fromEnvironment().backendBaseUrl,
      client: _client,
      personaSource: heldPartners,
    );
  }

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    _generation = widget.auth.generation;
    widget.auth.addListener(_changed);
  }

  void _changed() {
    setState(() {
      if (_generation != widget.auth.generation) {
        _resetHistory();
        _generation = widget.auth.generation;
        _navigator = GlobalKey<NavigatorState>();
      }
    });
  }

  @override
  void didUpdateWidget(AuthGate oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.auth != widget.auth) {
      _resetHistory();
      oldWidget.auth.removeListener(_changed);
      widget.auth.addListener(_changed);
      _generation = widget.auth.generation;
      _navigator = GlobalKey<NavigatorState>();
    }
  }

  @override
  void dispose() {
    _resetHistory();
    WidgetsBinding.instance.removeObserver(this);
    widget.auth.removeListener(_changed);
    super.dispose();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) widget.auth.checkSessionExpiry();
  }

  VoidCallback _endDeletedAccountSession(int generation) => () {
    unawaited(
      widget.auth
          .completeAccountDeletion(requestGeneration: generation)
          .catchError((Object _) {}),
    );
  };

  /// A preview record service only deletes its synthetic data, so it must
  /// never end a real account's session or report that account as deleted.
  /// Account deletion stays unavailable until a real record service is used.
  VoidCallback? _accountDeletedFor(RecordService records, int generation) =>
      records.isPreview && !widget.auth.isPreview
      ? null
      : _endDeletedAccountSession(generation);

  @override
  Widget build(BuildContext context) {
    if (widget.auth.identity == null) return AuthScreen(service: widget.auth);
    return ScaffoldMessenger(
      key: ValueKey(_generation),
      child: NavigatorPopHandler<Object?>(
        onPopWithResult: (_) => _navigator.currentState!.maybePop(),
        child: Navigator(
          key: _navigator,
          onGenerateRoute: (_) => MaterialPageRoute<void>(
            builder: (_) {
              final generation = widget.auth.generation;
              return HomeScreen(
                recordServiceFor: (personaId) => SessionRecordService(
                  backend: BackendService(widget.auth),
                  delegate: _recordService(personaId),
                ),
                accountDeletedFor: (records) =>
                    _accountDeletedFor(records, generation),
                history: _conversationService(),
                personas: _personaController(),
                consentHistory: defaultConsentHistory(
                  auth: widget.auth,
                  client: () => _client,
                  baseUrl: () => AppConfig.fromEnvironment().backendBaseUrl,
                ),
                accountEmail: widget.auth.identity!.email,
                accountCreatedAt: widget.auth.identity!.createdAt,
                onSignOut: widget.auth.signOut,
                onExpireSession: widget.auth is PreviewAuthService
                    ? (widget.auth as PreviewAuthService).expireSession
                    : null,
              );
            },
          ),
        ),
      ),
    );
  }
}
