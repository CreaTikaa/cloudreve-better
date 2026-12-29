package inventory

import (
	"context"
	"fmt"
	"slices"
	"testing"

	"github.com/cloudreve/Cloudreve/v4/ent"
	"github.com/cloudreve/Cloudreve/v4/ent/file"
	"github.com/cloudreve/Cloudreve/v4/inventory/types"
	"github.com/samber/lo"
	"github.com/stretchr/testify/require"
)

func (f *fileSearchFixture) star(t *testing.T, item *ent.File) {
	t.Helper()
	require.NoError(t, f.files.UpsertMetadata(context.Background(), item, map[string]string{MetadataStarred: ""}, nil))
}

func (f *fileSearchFixture) create(t *testing.T, parent *ent.File, name string, kind types.FileType) *ent.File {
	t.Helper()
	res, err := f.client.File.Create().SetName(name).SetOwnerID(f.owner).SetParent(parent).SetType(int(kind)).Save(context.Background())
	require.NoError(t, err)
	return res
}

func TestStarredFirstAcrossPages(t *testing.T) {
	f := newFileSearchFixture(t)
	ctx := context.Background()
	dir := f.create(t, f.roots[0], "dir", types.FileTypeFolder)
	var folders, files []string
	for i := 0; i < 4; i++ {
		item := f.create(t, dir, fmt.Sprintf("folder-%d", i), types.FileTypeFolder)
		if i == 2 {
			f.star(t, item)
		}
	}
	folders = []string{"folder-2", "folder-0", "folder-1", "folder-3"}
	for i := 0; i < 7; i++ {
		item := f.create(t, dir, fmt.Sprintf("file-%d", i), types.FileTypeFile)
		if i == 3 || i == 6 {
			f.star(t, item)
		}
	}
	files = []string{"file-3", "file-6", "file-0", "file-1", "file-2", "file-4", "file-5"}
	want := append(append([]string{}, folders...), files...)

	for _, cursor := range []bool{true, false} {
		for size := 1; size <= 12; size++ {
			t.Run(fmt.Sprintf("cursor=%v/%d", cursor, size), func(t *testing.T) {
				args := &ListFileParameters{PaginationArgs: &PaginationArgs{
					UseCursorPagination: cursor, PageSize: size, OrderBy: FileOrderStarred, Order: OrderDirectionDesc}}
				var got []string
				for page := 0; page < 20; page++ {
					args.Page = page
					res, err := f.files.GetChildFiles(ctx, args, f.owner, dir)
					require.NoError(t, err)
					got = append(got, lo.Map(res.Files, func(i *ent.File, _ int) string { return i.Name })...)
					if cursor && res.NextPageToken == "" || !cursor && len(got) >= res.TotalItems {
						break
					}
					args.PageToken = res.NextPageToken
				}
				require.Equal(t, want, got)
			})
		}
	}
}

func TestStarredUnder(t *testing.T) {
	f := newFileSearchFixture(t)
	ctx := context.Background()
	a := f.create(t, f.roots[0], "a", types.FileTypeFolder)
	b := f.create(t, a, "b", types.FileTypeFolder)
	deep := f.create(t, b, "deep", types.FileTypeFile)
	side := f.create(t, f.roots[1], "side", types.FileTypeFile)
	plain := f.create(t, a, "plain", types.FileTypeFile)
	f.star(t, deep)
	f.star(t, side)
	f.star(t, b)

	names := func(ids ...int) map[int][]string {
		res, err := f.files.StarredUnder(ctx, f.owner, ids)
		require.NoError(t, err)
		return lo.MapValues(res, func(v []*ent.File, _ int) []string {
			return lo.Map(v, func(i *ent.File, _ int) string { return i.Name })
		})
	}
	require.Empty(t, names())
	require.Empty(t, names(plain.ID))
	require.Equal(t, map[int][]string{deep.ID: {"deep"}}, names(deep.ID))
	require.Equal(t, map[int][]string{b.ID: {"b", "deep"}}, lo.MapValues(names(b.ID), func(v []string, _ int) []string { return sorted(v) }))
	require.Equal(t, map[int][]string{a.ID: {"b", "deep"}, side.ID: {"side"}},
		lo.MapValues(names(a.ID, side.ID, plain.ID), func(v []string, _ int) []string { return sorted(v) }))

	// Somebody else's favourites don't count, and neither do removed ones
	res, err := f.files.StarredUnder(ctx, f.owner+1, []int{a.ID})
	require.NoError(t, err)
	require.Empty(t, res)
	require.NoError(t, f.files.RemoveMetadata(ctx, side, MetadataStarred))
	require.Empty(t, names(side.ID))

	// Still found once its folder is in the trash, without a parent
	name, err := f.files.SoftDelete(ctx, a)
	require.NoError(t, err)
	require.Equal(t, name, f.client.File.Query().Where(file.ID(a.ID)).OnlyX(ctx).Name)
	require.Len(t, names(a.ID)[a.ID], 2)
}

func sorted(v []string) []string {
	slices.Sort(v)
	return v
}
