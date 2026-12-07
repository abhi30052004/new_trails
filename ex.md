# Frontend Improvement: Image Difference Selection and Full-Screen Image Viewer

## Objective

Improve the existing Image Difference / Visual Evidence section of the Website Monitoring System.

Currently, the difference-region selection is not working accurately, and users do not have a proper full-screen image viewing option.

Fix these issues while preserving the existing frontend theme, layout and backend architecture.

## 1. Fix Difference Region Selection

Audit the existing image-difference rendering and selection implementation.

Check:
- Incorrect bounding-box coordinates.
- Misaligned selection overlays.
- Incorrect scaling between original screenshots and displayed images.
- Image aspect-ratio mismatches.
- Incorrect coordinate mapping when images are resized.
- Multiple changed regions being merged incorrectly.
- Selection highlighting not matching the actual difference regions.

### Required behavior

- Highlight the exact detected changed regions.
- Draw bounding boxes around individual changed regions.
- Keep selection overlays accurately aligned with the original image.
- Clicking a detected region should highlight the corresponding region.
- Selecting a region should show its associated change information when available.
- Support multiple changed regions independently.
- Keep selection synchronized between Before, After and Difference images where coordinate mapping is valid.
- Provide a clear selected-region indicator.
- Allow users to clear the current selection.

### Coordinate Accuracy

Use the original image dimensions as the coordinate reference.

When displaying resized images, calculate the appropriate scaling factors and offsets.

Ensure that bounding boxes remain correctly positioned regardless of:
- Browser window size.
- Image display size.
- Image aspect ratio.
- Full-screen mode.
- Zoom level.

Do not calculate bounding boxes using displayed dimensions when the source image uses different dimensions.

## 2. Add Full-Screen Image Viewer

Provide a full-screen viewing option for all three images:

- Before Screenshot
- After Screenshot
- Difference Screenshot

### Required interactions

- Add an expand/full-screen icon to each image.
- Clicking it opens a large image viewer overlay.
- Display the selected image using the available screen space.
- Preserve its original aspect ratio.
- Support zoom in and zoom out.
- Support fit-to-screen.
- Support actual-size viewing where practical.
- Allow panning when zoomed in.
- Provide previous/next image navigation between Before, After and Difference.
- Add a clear close button.
- Support Escape to close the viewer.

The image viewer should not distort or crop the original screenshot.

## 3. Improve Difference Viewer Layout

Keep the existing application design and visual theme.

Improve the image comparison layout:

- Before and After should be easy to compare.
- Difference image should remain independently accessible.
- Show image labels clearly.
- Display detected change-region information.
- Avoid unnecessary scrolling and cramped image previews.
- Maintain responsive behavior.

## 4. Selection and Zoom Synchronization

When a user selects a changed region:

- Highlight the corresponding region in the image.
- Maintain accurate coordinates when switching between images.
- Preserve the selected region when opening full-screen mode.
- Ensure zooming does not cause selection overlays to move away from the actual changed region.

When no valid region coordinates exist, allow normal image viewing without displaying an incorrect selection.

## 5. Backend and Evidence Verification

Inspect the existing backend evidence data and verify that:

- Before, After and Difference images belong to the same change event.
- Bounding-box coordinates correspond to the original screenshot dimensions.
- Image dimensions and metadata are available.
- Invalid or missing evidence is handled safely.

Only modify backend code if an actual data or coordinate-generation issue is identified.

Do not change the existing change-detection logic unnecessarily.

## 6. Testing

Verify these scenarios:

1. Select a single detected change region.
2. Select multiple change regions.
3. Switch between Before, After and Difference.
4. Resize the browser window.
5. Open each image in full-screen mode.
6. Zoom in and out.
7. Pan a zoomed image.
8. Switch images while in full-screen mode.
9. Close the viewer using the close button and Escape.
10. Verify selection alignment after resizing and zooming.
11. Verify screenshots with different original dimensions.
12. Verify missing or invalid bounding-box data.

## Constraints

- Modify the existing Image Difference component.
- Reuse existing screenshot evidence and bounding-box data.
- Do not create a separate image comparison system.
- Do not introduce unnecessary dependencies.
- Preserve the existing frontend theme.
- Keep the implementation minimal and maintainable.
- Do not modify unrelated dashboard or monitoring functionality.

## Final Deliverable

Report:
- Root cause of incorrect region selection.
- Files modified.
- Selection alignment improvements.
- Full-screen viewer functionality.
- Zoom and navigation behavior.
- Test results.
- Any remaining limitations.