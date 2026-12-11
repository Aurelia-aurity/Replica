import 'dart:async';

import 'package:flutter/material.dart';

import '../chat/ai_disclosure_sheet.dart';
import '../chat/chat_screen.dart';
import '../chat/partner_field.dart';
import '../profile/persona_models.dart';
import '../shared/conversation_widgets.dart';
import 'conversation.dart';
import 'conversation_service.dart';

/// [conversationName] is the partner name set in SC-13 ([conversationTitle]).
/// There is no stand-in title: a conversation is only opened once its partner
/// has a name. [onFixPartner] opens where a partner value the server refused
/// is fixed; the title follows the name it reports.
Future<void> openConversation(
  BuildContext context,
  ConversationService service,
  Conversation conversation, {
  bool? voice,
  required String conversationName,
  PartnerFixer? onFixPartner,
}) => Navigator.of(context).push<void>(
  MaterialPageRoute(
    builder: (_) => _ConversationRoute(
      service: service,
      conversation: conversation,
      conversationName: conversationName,
      voice: voice ?? conversation.lastVoice,
      onFixPartner: onFixPartner,
    ),
  ),
);

class _ConversationRoute extends StatefulWidget {
  const _ConversationRoute({
    required this.service,
    required this.conversation,
    required this.conversationName,
    required this.voice,
    this.onFixPartner,
  });

  final ConversationService service;
  final Conversation conversation;
  final String conversationName;
  final bool voice;
  final PartnerFixer? onFixPartner;

  @override
  State<_ConversationRoute> createState() => _ConversationRouteState();
}

class _ConversationRouteState extends State<_ConversationRoute> {
  late final ConversationChatService _chat;
  late Conversation _conversation;
  late String _conversationName;
  Timer? _refreshTimer;

  @override
  void initState() {
    super.initState();
    _conversation = widget.conversation;
    _conversationName = widget.conversationName;
    _chat = ConversationChatService(widget.service, _conversation.id);
    _scheduleRefresh();
  }

  /// Opens where [field] of this conversation's partner is fixed, then shows
  /// the partner's name as it is once that screen is closed.
  Future<void> _fixPartner(PartnerField field) async {
    final name = await widget.onFixPartner!(_conversation.personaId, field);
    if (mounted && name != null && name != _conversationName) {
      setState(() => _conversationName = name);
    }
  }

  void _scheduleRefresh() {
    if (_conversation.pending) {
      _refreshTimer = Timer(pendingTurnRefreshInterval, _refreshPendingTurns);
    }
  }

  Future<void> _refreshPendingTurns() async {
    try {
      final latest = await widget.service.get(_conversation.id);
      if (!mounted || latest.id != _conversation.id) return;
      if (!latest.pending) {
        setState(() => _conversation = latest);
      }
    } catch (_) {
      // Keep the last confirmed status if history could not be refreshed.
    } finally {
      if (mounted) _scheduleRefresh();
    }
  }

  @override
  void dispose() {
    _refreshTimer?.cancel();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final conversation = _conversation;
    return ChatScreen(
      // When the pending request finishes, display the newly fetched turns.
      key: ObjectKey(conversation),
      service: _chat,
      // Chosen when the conversation was opened from the partners the app
      // holds, so a renamed partner keeps its new name after a refresh.
      conversationName: _conversationName,
      onFixPartner: widget.onFixPartner == null ? null : _fixPartner,
      initialVoiceMode: widget.voice,
      acknowledgedAt: conversation.acknowledgedAt,
      initialMessages: conversation.messages,
      initialReplies: conversation.replyMetadata,
      historyNotice: conversation.hasFailedTurns
          ? '이전에 처리하지 못한 메시지가 있어요. 새 메시지로 대화를 이어갈 수 있어요.'
          : null,
      blockedReason: conversation.pending
          ? '아직 처리 중인 메시지가 있어요. 상태를 다시 확인할 때까지 기다리거나 이력에서 새로고침해 주세요.'
          : null,
    );
  }
}

/// Shown when a conversation is attempted without a named partner. The home
/// card says what to do (create the profile, or retry loading it).
const partnerMissingNotice = '대화 상대를 확인할 수 없어요. 홈에서 대화 상대를 확인해 주세요.';

/// Title for [conversation]: the current name of its partner among
/// [partners] (the ones the app holds, updated by SC-13 at once), else the
/// name the conversation service reported. The service's name can be older
/// than a rename, so it is only used for a partner the app does not hold.
/// Null when neither is known; the conversation is then not opened.
String? conversationTitle(
  Conversation conversation,
  Iterable<Persona> partners,
) {
  for (final partner in partners) {
    if (partner.id == conversation.personaId) return partner.label;
  }
  return conversation.personaName;
}

/// Shown before a new conversation when the partner has no confirmed record
/// (#137). A confirmed record counts before the server has reflected it.
const noConfirmedRecordNotice = '아직 확정 기록이 없어요. 기록을 올리거나 확인해주세요.';

/// Shown when it could not be told whether the partner has such a record.
const recordCheckFailedNotice = '기록을 확인하지 못했어요. 다시 시도해 주세요.';

/// Checks, before a new conversation, that the partner has a confirmed
/// record ([hasConfirmedRecord]). True means the conversation may start
/// (the caller still checks that [context] is mounted).
///
/// Without one, [noConfirmedRecordNotice] is shown: 확인 runs [onShowRecords]
/// (the records tab), 취소 or dismissing it runs [onCancel] (home). When the
/// check fails it is not taken for "no records": [onCheckFailed] runs instead
/// (a retry notice). Nothing runs once [context] is gone.
Future<bool> checkRecordsBeforeChat(
  BuildContext context, {
  required Future<bool> Function() hasConfirmedRecord,
  required VoidCallback onShowRecords,
  required VoidCallback onCancel,
  required VoidCallback onCheckFailed,
}) async {
  final bool confirmed;
  try {
    confirmed = await hasConfirmedRecord();
  } catch (_) {
    if (context.mounted) onCheckFailed();
    return false;
  }
  if (confirmed) return true;
  if (!context.mounted) return false;
  final showRecords = await showDialog<bool>(
    context: context,
    // Keep the dialog in the account's navigation tree so it closes with
    // that tree when the session ends.
    useRootNavigator: false,
    builder: (dialogContext) => AlertDialog(
      content: const Text(noConfirmedRecordNotice),
      actions: [
        TextButton(
          onPressed: () => Navigator.pop(dialogContext, false),
          child: const Text('취소'),
        ),
        TextButton(
          onPressed: () => Navigator.pop(dialogContext, true),
          child: const Text('확인'),
        ),
      ],
    ),
  );
  if (!context.mounted) return false;
  showRecords == true ? onShowRecords() : onCancel();
  return false;
}

/// Starts a conversation with [persona] (the partner picked on the home card)
/// after the AI notice, then opens it.
Future<void> startConversation(
  BuildContext context,
  ConversationService service, {
  bool voice = false,
  required Persona persona,
  PartnerFixer? onFixPartner,
}) async {
  final acknowledgedAt = await showAiDisclosure(
    context,
    isDemo: service.isDemo,
  );
  if (acknowledgedAt == null || !context.mounted) return;
  final personaService = service is PersonaConversationService
      ? service as PersonaConversationService
      : null;
  final conversation = personaService != null
      ? await personaService.createForPersona(
          persona.id,
          acknowledgedAt,
          voice: voice,
        )
      : await service.create(acknowledgedAt, voice: voice);
  if (!context.mounted) return;
  await openConversation(
    context,
    service,
    conversation,
    voice: voice,
    conversationName: persona.label,
    onFixPartner: onFixPartner,
  );
}

class HistoryScreen extends StatefulWidget {
  const HistoryScreen({
    super.key,
    required this.service,
    this.bottomNavigationBar,
    this.selectedPersona,
    this.partners = const [],
    this.hasConfirmedRecord,
    this.onShowRecords,
    this.onGoHome,
    this.onRecordCheckFailed,
    this.onFixPartner,
  });
  final ConversationService service;
  final Widget? bottomNavigationBar;

  /// Opens where a partner value the server refused in a conversation is
  /// fixed ([PartnerField]). Null shows only the notice naming the place.
  final PartnerFixer? onFixPartner;

  /// Whether a partner has a confirmed record, asked before a new
  /// conversation ([checkRecordsBeforeChat]). Null skips the check (demo).
  final Future<bool> Function(Persona persona)? hasConfirmedRecord;

  /// Opens the records tab (확인 on [noConfirmedRecordNotice]).
  final VoidCallback? onShowRecords;

  /// Opens the home tab (취소 on [noConfirmedRecordNotice]).
  final VoidCallback? onGoHome;

  /// Shows [recordCheckFailedNotice] with a retry, so the home screen can
  /// close it when this tab is left. Null shows it here.
  final void Function(VoidCallback retry)? onRecordCheckFailed;

  /// Partner picked on the home card. New conversations are started with it.
  /// Null while there is no partner (or it is not loaded): nothing can be
  /// started then.
  final Persona? selectedPersona;

  /// Every partner the app holds, for conversation titles. Without them only
  /// [selectedPersona] is known.
  final List<Persona> partners;
  @override
  State<HistoryScreen> createState() => _HistoryScreenState();
}

class _HistoryScreenState extends State<HistoryScreen> {
  List<Conversation> _items = [];
  bool _loading = true, _failed = false, _starting = false;
  bool _confirming = false;
  String? _opening;
  final _deleting = <String>{};
  int _request = 0;

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    final request = ++_request;
    setState(() {
      _loading = true;
      _failed = false;
    });
    try {
      final items = await widget.service.list();
      if (!mounted || request != _request) return;
      items.sort((a, b) {
        final date = b.lastAt.compareTo(a.lastAt);
        return date == 0 ? b.id.compareTo(a.id) : date;
      });
      setState(() => _items = items);
    } catch (_) {
      if (mounted && request == _request) setState(() => _failed = true);
    } finally {
      if (mounted && request == _request) setState(() => _loading = false);
    }
  }

  void _notice(String text, {VoidCallback? retry}) {
    ScaffoldMessenger.of(context).hideCurrentSnackBar();
    ScaffoldMessenger.of(context).showSnackBar(
      SnackBar(
        content: Text(text),
        action: retry == null
            ? null
            : SnackBarAction(label: '다시 시도', onPressed: retry),
      ),
    );
  }

  Future<void> _start() async {
    if (_starting || _opening != null) return;
    final persona = widget.selectedPersona;
    if (persona == null) {
      _notice(partnerMissingNotice);
      return;
    }
    setState(() => _starting = true);
    try {
      final hasConfirmedRecord = widget.hasConfirmedRecord;
      if (hasConfirmedRecord != null &&
          !await checkRecordsBeforeChat(
            context,
            hasConfirmedRecord: () => hasConfirmedRecord(persona),
            onShowRecords: () => widget.onShowRecords?.call(),
            onCancel: () => widget.onGoHome?.call(),
            onCheckFailed: () {
              // This screen is gone once its tab is left.
              void retry() {
                if (mounted) _start();
              }

              final show = widget.onRecordCheckFailed;
              show != null
                  ? show(retry)
                  : _notice(recordCheckFailedNotice, retry: retry);
            },
          )) {
        return;
      }
      if (!mounted) return;
      final voice = await showModalBottomSheet<bool>(
        context: context,
        backgroundColor: Colors.white,
        shape: const RoundedRectangleBorder(
          borderRadius: BorderRadius.vertical(top: Radius.circular(24)),
        ),
        builder: (sheetContext) => SafeArea(
          child: SingleChildScrollView(
            padding: const EdgeInsets.all(24),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                const Text(
                  '어떤 방식으로 대화할까요?',
                  style: TextStyle(fontSize: 20, fontWeight: FontWeight.w700),
                ),
                const SizedBox(height: 24),
                FilledButton.icon(
                  onPressed: () => Navigator.pop(sheetContext, false),
                  icon: const Icon(Icons.chat_bubble_outline),
                  label: const Text('텍스트로 대화'),
                ),
                const SizedBox(height: 12),
                OutlinedButton.icon(
                  onPressed: () => Navigator.pop(sheetContext, true),
                  icon: const Icon(Icons.mic_none),
                  label: const Text('음성으로 대화'),
                ),
                const SizedBox(height: 12),
                TextButton(
                  onPressed: () => Navigator.pop(sheetContext),
                  child: const Text('취소'),
                ),
              ],
            ),
          ),
        ),
      );
      if (voice == null || !mounted) return;
      await startConversation(
        context,
        widget.service,
        voice: voice,
        persona: persona,
        onFixPartner: widget.onFixPartner,
      );
      if (mounted) await _load();
    } catch (_) {
      if (mounted) _notice('새 대화를 열지 못했어요. 대화 상대와 연결 상태를 확인해 주세요.');
    } finally {
      if (mounted) setState(() => _starting = false);
    }
  }

  Future<void> _open(Conversation item) async {
    if (_opening != null || _starting || _deleting.isNotEmpty) return;
    setState(() => _opening = item.id);
    try {
      final latest = await widget.service.get(item.id);
      if (!mounted) return;
      final selected = widget.selectedPersona;
      final name = conversationTitle(
        latest,
        widget.partners.isNotEmpty ? widget.partners : [?selected],
      );
      if (name == null) {
        _notice(partnerMissingNotice);
        return;
      }
      await openConversation(
        context,
        widget.service,
        latest,
        conversationName: name,
        onFixPartner: widget.onFixPartner,
      );
      if (mounted) await _load();
    } catch (_) {
      if (mounted) {
        _notice(
          '대화를 불러오지 못했어요.',
          // The notice can outlive this screen (another tab).
          retry: () {
            if (mounted) _open(item);
          },
        );
      }
    } finally {
      if (mounted) setState(() => _opening = null);
    }
  }

  Future<void> _delete(Conversation item) async {
    if (_confirming ||
        _deleting.isNotEmpty ||
        _opening != null ||
        _starting ||
        _loading) {
      return;
    }
    _confirming = true;
    final confirmed = await showDialog<bool>(
      context: context,
      // Keep the dialog in the account's navigation tree so it closes with
      // that tree when the session ends.
      useRootNavigator: false,
      builder: (context) => AlertDialog(
        title: const Text('대화를 삭제할까요?'),
        content: Text(
          '“${item.firstQuestion}”\n\n이 대화와 메시지가 삭제됩니다. 되돌릴 수 없어요. 업로드한 원본 기록은 유지됩니다.',
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context, false),
            child: const Text('취소'),
          ),
          TextButton(
            onPressed: () => Navigator.pop(context, true),
            style: TextButton.styleFrom(
              foregroundColor: const Color(0xFFB42318),
            ),
            child: const Text('삭제'),
          ),
        ],
      ),
    );
    _confirming = false;
    if (confirmed != true || !mounted) return;
    // Supersede any in-flight refresh so it cannot resurrect a deleted item.
    _request++;
    setState(() {
      _deleting.add(item.id);
      _loading = false;
    });
    try {
      await widget.service.delete(item.id);
      if (!mounted) return;
      setState(() => _items.removeWhere((entry) => entry.id == item.id));
      _notice('대화가 삭제되었어요.');
    } catch (_) {
      if (mounted) {
        _notice('대화를 삭제하지 못했어요. 이력은 그대로 유지돼요.', retry: () => _delete(item));
      }
    } finally {
      if (mounted) setState(() => _deleting.remove(item.id));
    }
  }

  @override
  Widget build(BuildContext context) {
    final now = DateTime.now();
    String? previousGroup;
    return Scaffold(
      backgroundColor: replicaBackground,
      appBar: AppBar(
        backgroundColor: replicaBackground,
        surfaceTintColor: Colors.transparent,
        title: const Text('대화', style: TextStyle(fontWeight: FontWeight.w700)),
        actions: [
          IconButton(
            tooltip: '대화 이력 새로고침',
            onPressed: _loading || _deleting.isNotEmpty ? null : _load,
            icon: const Icon(Icons.refresh),
          ),
          Padding(
            padding: const EdgeInsets.only(right: 16),
            child: FilledButton.icon(
              onPressed: _starting || _opening != null || _deleting.isNotEmpty
                  ? null
                  : _start,
              icon: const Icon(Icons.add, size: 18),
              label: const Text('새 대화'),
            ),
          ),
        ],
      ),
      bottomNavigationBar: widget.bottomNavigationBar,
      body: SafeArea(
        child: Center(
          child: ConstrainedBox(
            constraints: const BoxConstraints(maxWidth: 720),
            child: RefreshIndicator(
              onRefresh: () async {
                if (_deleting.isEmpty) await _load();
              },
              child: ListView(
                padding: const EdgeInsets.all(20),
                physics: const AlwaysScrollableScrollPhysics(),
                children: [
                  if (widget.service.isDemo)
                    const Padding(
                      padding: EdgeInsets.only(bottom: 20),
                      child: Text(
                        '미리보기 · 대화는 이번 로그인 동안만 보관돼요.',
                        style: TextStyle(
                          fontSize: 12,
                          color: Color(0xFF68766F),
                        ),
                      ),
                    ),
                  if (_loading)
                    const Padding(
                      padding: EdgeInsets.all(32),
                      child: Center(
                        child: CircularProgressIndicator(
                          semanticsLabel: '대화 이력 불러오는 중',
                        ),
                      ),
                    )
                  else if (_failed)
                    _state(
                      Icons.cloud_off_outlined,
                      '대화 이력을 불러오지 못했어요.',
                      TextButton.icon(
                        onPressed: _load,
                        icon: const Icon(Icons.refresh),
                        label: const Text('다시 시도'),
                      ),
                    )
                  else if (_items.isEmpty)
                    _state(
                      Icons.chat_bubble_outline,
                      '아직 나눈 대화가 없어요',
                      FilledButton.icon(
                        onPressed: _starting ? null : _start,
                        icon: const Icon(Icons.add),
                        label: const Text('새 대화'),
                      ),
                    )
                  else
                    for (final item in _items) ...[
                      if (previousGroup !=
                          conversationDateGroup(item.lastAt, now))
                        Padding(
                          padding: const EdgeInsets.fromLTRB(4, 12, 4, 10),
                          child: Text(
                            previousGroup = conversationDateGroup(
                              item.lastAt,
                              now,
                            ),
                            style: const TextStyle(
                              color: Color(0xFF68766F),
                              fontWeight: FontWeight.w600,
                            ),
                          ),
                        ),
                      Padding(
                        padding: const EdgeInsets.only(bottom: 10),
                        child: ConversationHistoryTile(
                          key: ValueKey(item.id),
                          item: item,
                          busy:
                              _deleting.contains(item.id) ||
                              _opening == item.id,
                          onOpen: () => _open(item),
                          onDelete: () => _delete(item),
                        ),
                      ),
                    ],
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }

  Widget _state(IconData icon, String title, Widget action) => Padding(
    padding: const EdgeInsets.symmetric(vertical: 64),
    child: Column(
      children: [
        Icon(icon, size: 40, color: replicaGreen),
        const SizedBox(height: 20),
        Text(title, textAlign: TextAlign.center),
        const SizedBox(height: 20),
        action,
      ],
    ),
  );
}

class ConversationHistoryTile extends StatefulWidget {
  const ConversationHistoryTile({
    super.key,
    required this.item,
    required this.onOpen,
    required this.onDelete,
    this.busy = false,
  });
  final Conversation item;
  final VoidCallback onOpen, onDelete;
  final bool busy;
  @override
  State<ConversationHistoryTile> createState() =>
      _ConversationHistoryTileState();
}

class _ConversationHistoryTileState extends State<ConversationHistoryTile> {
  bool _revealed = false;
  @override
  Widget build(BuildContext context) => ClipRRect(
    borderRadius: BorderRadius.circular(18),
    child: Stack(
      children: [
        if (_revealed)
          Positioned.fill(
            child: Align(
              alignment: Alignment.centerRight,
              child: SizedBox(
                width: 84,
                height: double.infinity,
                child: Material(
                  color: const Color(0xFFB42318),
                  child: InkWell(
                    onTap: widget.busy
                        ? null
                        : () {
                            setState(() => _revealed = false);
                            widget.onDelete();
                          },
                    child: const Column(
                      mainAxisAlignment: MainAxisAlignment.center,
                      children: [
                        Icon(Icons.delete_outline, color: Colors.white),
                        SizedBox(height: 4),
                        Text('삭제', style: TextStyle(color: Colors.white)),
                      ],
                    ),
                  ),
                ),
              ),
            ),
          ),
        GestureDetector(
          onHorizontalDragUpdate: widget.busy
              ? null
              : (details) {
                  if (details.delta.dx.abs() > 1) {
                    setState(() => _revealed = details.delta.dx < 0);
                  }
                },
          child: AnimatedContainer(
            duration: const Duration(milliseconds: 160),
            transform: Matrix4.translationValues(_revealed ? -84 : 0, 0, 0),
            child: Material(
              color: Colors.white,
              shape: RoundedRectangleBorder(
                borderRadius: BorderRadius.circular(18),
                side: const BorderSide(color: replicaBorder),
              ),
              child: ListTile(
                contentPadding: const EdgeInsets.symmetric(
                  horizontal: 16,
                  vertical: 8,
                ),
                onTap: widget.busy
                    ? null
                    : () {
                        if (_revealed) {
                          setState(() => _revealed = false);
                        } else {
                          widget.onOpen();
                        }
                      },
                leading: CircleAvatar(
                  backgroundColor: const Color(0xFFE3EFEB),
                  foregroundColor: replicaGreen,
                  child: Icon(
                    widget.item.lastVoice
                        ? Icons.mic_none
                        : Icons.chat_bubble_outline,
                    size: 20,
                  ),
                ),
                title: Text(
                  widget.item.firstQuestion,
                  maxLines: 2,
                  overflow: TextOverflow.ellipsis,
                  style: const TextStyle(
                    fontSize: 15,
                    fontWeight: FontWeight.w500,
                  ),
                ),
                subtitle: Padding(
                  padding: const EdgeInsets.only(top: 6),
                  child: Text(
                    '${conversationTime(widget.item.lastAt)}\n${widget.item.lastVoice ? '음성' : '텍스트'} · 메시지 ${widget.item.messageCount}개',
                    style: const TextStyle(
                      color: Color(0xFF68766F),
                      fontSize: 12,
                      height: 1.5,
                    ),
                  ),
                ),
                trailing: widget.busy
                    ? const SizedBox(
                        width: 20,
                        height: 20,
                        child: CircularProgressIndicator(strokeWidth: 2),
                      )
                    : IconButton(
                        tooltip: '대화 삭제',
                        onPressed: () {
                          setState(() => _revealed = false);
                          widget.onDelete();
                        },
                        icon: const Icon(
                          Icons.more_horiz,
                          color: Color(0xFF68766F),
                        ),
                      ),
              ),
            ),
          ),
        ),
      ],
    ),
  );
}
