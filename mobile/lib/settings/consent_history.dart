import '../services/api_client.dart';

/// A record's file name and the time its use was agreed to, as
/// `GET /records` reports them (`original_name`, `consent_at`). SC-12 shows
/// only these two; the consent wording and its version are not agreed yet.
class ConsentRecord {
  const ConsentRecord({
    required this.id,
    required this.name,
    required this.createdAt,
    this.consentAt,
  });

  /// Reads one record object of the list. Throws [FormatException] when the
  /// fields every record has (`id`, `original_name`, `created_at`) are
  /// missing. A consent time that is absent or unreadable is kept as null:
  /// the record is shown without consent information, never as consented.
  factory ConsentRecord.fromJson(Object? json) {
    if (json is! Map) throw const FormatException('record is not an object');
    final id = json['id'];
    final name = json['original_name'];
    final createdAt = json['created_at'];
    final parsedCreatedAt = createdAt is String
        ? DateTime.tryParse(createdAt)
        : null;
    if (id is! String || name is! String || parsedCreatedAt == null) {
      throw const FormatException('record fields missing');
    }
    final consentAt = json['consent_at'];
    return ConsentRecord(
      id: id,
      name: name,
      createdAt: parsedCreatedAt,
      consentAt: consentAt is String ? DateTime.tryParse(consentAt) : null,
    );
  }

  final String id;
  final String name;
  final DateTime createdAt;

  /// When the user agreed to the record's use. Null means the server gave
  /// no consent information, which is not the same as having consented.
  final DateTime? consentAt;
}

/// One page of consent records. [nextOffset] is where the next page starts,
/// or null when the server had no more records to give.
class ConsentHistoryPage {
  const ConsentHistoryPage({required this.items, this.nextOffset});
  final List<ConsentRecord> items;
  final int? nextOffset;
}

/// The account's records with their consent, newest first, page by page.
abstract interface class ConsentHistoryService {
  Future<ConsentHistoryPage> page({required int offset});
}

/// `GET /records` without `persona_id`: every record of the account. Records
/// being deleted are left out. The list has no total count, so the app never
/// shows how many records the account has; it only knows whether a page was
/// full (more may follow).
class ApiConsentHistoryService implements ConsentHistoryService {
  ApiConsentHistoryService(this.api, {this.pageSize = 50});
  final ApiClient api;

  /// Records asked for at once (the contract allows 1–100).
  final int pageSize;

  @override
  Future<ConsentHistoryPage> page({required int offset}) async {
    final json = await api.request(
      'GET',
      '/records',
      query: {'limit': '$pageSize', 'offset': '$offset'},
    );
    final items = json is Map ? json['items'] : null;
    if (items is! List) throw const FormatException('items missing');
    final records = [
      for (final item in items)
        if (!(item is Map && item['status'] == 'deleting'))
          ConsentRecord.fromJson(item),
    ];
    return ConsentHistoryPage(
      items: records,
      // A full page may be followed by more. The offset counts what the
      // server gave, records left out here included.
      nextOffset: items.length < pageSize ? null : offset + items.length,
    );
  }
}

/// Consent records kept on the device for a preview login; no request is
/// sent. [source] gives every record, newest first.
class PreviewConsentHistoryService implements ConsentHistoryService {
  PreviewConsentHistoryService(this.source, {this.pageSize = 50});
  final Future<List<ConsentRecord>> Function() source;
  final int pageSize;

  @override
  Future<ConsentHistoryPage> page({required int offset}) async {
    final all = await source();
    final items = all.skip(offset).take(pageSize).toList();
    final end = offset + items.length;
    return ConsentHistoryPage(
      items: items,
      nextOffset: end < all.length ? end : null,
    );
  }
}
