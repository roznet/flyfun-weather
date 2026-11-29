import SwiftUI

/// Picker for weather model selection.
///
/// On the cross-section it also carries compare mode (#1044): a "Compare
/// models" entry under a divider turns it on, and picking any model leaves it
/// (the binding's setter does that). While compare is on the pill reads
/// `Compare · N` in a filled tint, so the mode is obvious at a glance.
struct ModelSelectorView: View {
    @Binding var selectedModel: String
    let models: [String]
    /// Compare entry: nil hides it (fewer than two models, or a caller with no
    /// compare mode).
    var onCompare: (() -> Void)? = nil
    var compareOn: Bool = false
    /// Models in the comparison, for the label.
    var compareCount: Int = 0

    var body: some View {
        Menu {
            ForEach(models, id: \.self) { model in
                Button {
                    selectedModel = model
                } label: {
                    HStack {
                        Text(model.uppercased())
                        if model == selectedModel && !compareOn {
                            Image(systemName: "checkmark")
                        }
                    }
                }
            }
            if let onCompare, models.count >= 2 {
                Divider()
                Button(action: onCompare) {
                    Label {
                        Text("Compare models")
                    } icon: {
                        Image(systemName: compareOn ? "checkmark" : "square.stack.3d.up")
                    }
                }
                .accessibilityIdentifier("crossSectionCompareEntry")
            }
        } label: {
            if compareOn {
                HStack(spacing: 4) {
                    Image(systemName: "square.stack.3d.up")
                        .font(.caption)
                    Text("Compare · \(compareCount)")
                        .font(.caption.bold())
                    Image(systemName: "chevron.down")
                        .font(.caption2)
                }
                .foregroundStyle(.white)
                .padding(.horizontal, 8)
                .padding(.vertical, 4)
                .background(Color.accentColor)
                .clipShape(Capsule())
            } else {
                HStack(spacing: 4) {
                    Image(systemName: "cloud.sun")
                        .font(.caption)
                    Text(selectedModel.uppercased())
                        .font(.caption.bold())
                    Image(systemName: "chevron.down")
                        .font(.caption2)
                }
                .padding(.horizontal, 8)
                .padding(.vertical, 4)
                .background(Color.accentColor.opacity(0.1))
                .clipShape(Capsule())
            }
        }
        .buttonStyle(.plain)
        .accessibilityIdentifier("crossSectionModelMenu")
        .accessibilityValue(compareOn ? "Comparing \(compareCount) models" : selectedModel.uppercased())
    }
}
