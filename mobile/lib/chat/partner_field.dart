import '../services/backend_service.dart';

/// A stored value of the conversation partner that the server refused before
/// the AI call: 422 `INVALID_INPUT` whose `field` is `display_name` or
/// `provider_address` (#179, #183). The message the user sent was not the
/// problem, so the chat says where to fix the value instead of asking to
/// check the input, and sending again does not help until it is fixed.
enum PartnerField {
  /// `display_name`: the partner's name, fixed in SC-13.
  displayName,

  /// `provider_address`: how the partner addresses the user, fixed in SC-07.
  providerAddress;

  /// The partner value [failure] is about, or null for any other failure.
  static PartnerField? of(BackendFailure failure) {
    if (failure.code != 'INVALID_INPUT') return null;
    return switch (failure.field) {
      'display_name' => displayName,
      'provider_address' => providerAddress,
      _ => null,
    };
  }

  /// Says what to fix and where, also when no screen can be opened from the
  /// chat. The places are named as SC-07 labels them.
  String get notice => switch (this) {
    displayName =>
      "대화 상대 이름을 확인해 주세요. 말투 프로필의 '대화 상대 이름 수정'에서 1~50자로 고칠 수 있어요.",
    providerAddress =>
      "나를 부르는 호칭을 확인해 주세요. 말투 프로필의 '나를 부르는 호칭'에서 1~50자로 고치거나 비울 수 있어요.",
  };

  /// Label of the button that opens the screen fixing this value.
  String get action => switch (this) {
    displayName => '이름 수정',
    providerAddress => '호칭 수정',
  };
}

/// Opens the screen fixing [field] of a conversation's partner (SC-13 for
/// the name, SC-07 for the form of address) and completes once it is closed.
typedef PartnerFixLauncher = Future<void> Function(PartnerField field);

/// [PartnerFixLauncher] for the partner [personaId]. Completes with the
/// partner's name once the screen is closed, so an open conversation can
/// show a renamed partner; null when the partner is not known.
typedef PartnerFixer = Future<String?> Function(
  String personaId,
  PartnerField field,
);
