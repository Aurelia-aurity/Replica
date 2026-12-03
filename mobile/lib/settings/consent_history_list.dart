import 'package:flutter/material.dart';

import '../services/backend_service.dart';
import 'consent_history.dart';

const _text = Color(0xFF17201C);
const _muted = Color(0xFF5A6560);
const _warning = Color(0xFF9A5B00);
const _border = Color(0xFFDDE3E0);

/// The record consent list of SC-12's "기록 사용 동의 내역" sheet: loading,
/// an empty list, records without consent information, a failed load with
/// retry, and loading more. Never shows a record count, since the list has
/// no total and the records loaded so far are not all of them.
class ConsentHistoryList extends StatefulWidget {
  const ConsentHistoryList({super.key, required this.service});
  final ConsentHistoryService service;

  @override
  State<ConsentHistoryList> createState() => _ConsentHistoryListState();
}

class _ConsentHistoryListState extends State<ConsentHistoryList> {
  final _items = <ConsentRecord>[];
  final _ids = <String>{};

  /// Where the next page starts; null when there is none.
  int? _nextOffset = 0;
  bool _loading = false;
  Object? _failure;

  @override
  void initState() {
    super.initState();
    _load();
  }

  bool get _loaded => _items.isNotEmpty || _nextOffset != 0;

  Future<void> _load() async {
    final offset = _nextOffset;
    if (_loading || offset == null) return;
    setState(() {
      _loading = true;
      _failure = null;
    });
    try {
      final page = await widget.service.page(offset: offset);
      if (!mounted) return;
      setState(() {
        // Records added or removed between pages move the offsets, so a
        // record can come again on the next page: keep it once.
        for (final item in page.items) {
          if (_ids.add(item.id)) _items.add(item);
        }
        _nextOffset = page.nextOffset;
        _loading = false;
      });
    } catch (failure) {
      if (!mounted) return;
      setState(() {
        _failure = failure;
        _loading = false;
      });
    }
  }

  String get _failureText {
    final failure = _failure;
    return failure is BackendFailure &&
            failure.kind == BackendFailureKind.network
        ? '연결 상태를 확인하고 다시 시도해 주세요.'
        : '잠시 후 다시 시도해 주세요.';
  }

  @override
  Widget build(BuildContext context) {
    if (!_loaded) {
      if (_failure != null) {
        return _Message(
          icon: Icons.error_outline,
          title: '동의 내역을 불러오지 못했어요',
          body: _failureText,
          action: OutlinedButton(onPressed: _load, child: const Text('다시 시도')),
        );
      }
      return const Padding(
        padding: EdgeInsets.symmetric(vertical: 24),
        child: Column(
          children: [
            SizedBox.square(
              dimension: 28,
              child: CircularProgressIndicator(strokeWidth: 3),
            ),
            SizedBox(height: 12),
            Text('동의 내역을 불러오는 중이에요', textAlign: TextAlign.center),
          ],
        ),
      );
    }
    if (_items.isEmpty && _nextOffset == null) {
      return const _Message(
        icon: Icons.fact_check_outlined,
        title: '아직 올린 기록이 없어요',
        body: '기록을 올릴 때 자료 사용에 동의하면 여기에서 파일 이름과 동의 시각을 확인할 수 있어요.',
      );
    }
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        for (final item in _items) ...[
          _ConsentTile(record: item),
          const SizedBox(height: 10),
        ],
        if (_failure != null) ...[
          const SizedBox(height: 4),
          Text(
            '더 불러오지 못했어요. $_failureText',
            textAlign: TextAlign.center,
            style: const TextStyle(color: _warning),
          ),
          const SizedBox(height: 8),
        ],
        if (_nextOffset != null)
          OutlinedButton(
            onPressed: _loading ? null : _load,
            child: Text(
              _loading
                  ? '불러오는 중…'
                  : _failure != null
                  ? '다시 시도'
                  : '더 불러오기',
            ),
          ),
      ],
    );
  }
}

class _Message extends StatelessWidget {
  const _Message({
    required this.icon,
    required this.title,
    required this.body,
    this.action,
  });
  final IconData icon;
  final String title;
  final String body;
  final Widget? action;

  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.symmetric(vertical: 12),
    child: Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Icon(icon, size: 40, color: _muted),
        const SizedBox(height: 16),
        Text(
          title,
          textAlign: TextAlign.center,
          style: const TextStyle(fontWeight: FontWeight.w600, color: _text),
        ),
        const SizedBox(height: 8),
        Text(body, textAlign: TextAlign.center),
        if (action != null) ...[const SizedBox(height: 16), action!],
      ],
    ),
  );
}

String _dateTime(DateTime value) {
  final local = value.toLocal();
  String two(int n) => n.toString().padLeft(2, '0');
  return '${local.year.toString().padLeft(4, '0')}.${two(local.month)}.'
      '${two(local.day)} ${two(local.hour)}:${two(local.minute)}';
}

/// One record: its file name and when the user consented (SC-12).
class _ConsentTile extends StatelessWidget {
  const _ConsentTile({required this.record});
  final ConsentRecord record;

  @override
  Widget build(BuildContext context) {
    final consentAt = record.consentAt;
    return DecoratedBox(
      decoration: BoxDecoration(
        border: Border.all(color: _border),
        borderRadius: BorderRadius.circular(12),
      ),
      child: Padding(
        padding: const EdgeInsets.all(14),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Text(
              record.name,
              style: const TextStyle(fontWeight: FontWeight.w600, color: _text),
            ),
            const SizedBox(height: 6),
            if (consentAt == null) ...[
              const Text(
                '동의 정보 미제공',
                style: TextStyle(fontWeight: FontWeight.w600, color: _warning),
              ),
              const Text(
                '서버에서 이 기록의 동의 시각을 받지 못했어요. 동의한 것으로 표시하지 않아요.',
                style: TextStyle(fontSize: 13),
              ),
            ] else
              Text(
                '동의 시각 · ${_dateTime(consentAt)}',
                style: const TextStyle(fontSize: 13),
              ),
          ],
        ),
      ),
    );
  }
}
